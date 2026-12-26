"""Built-in X (Twitter) Likes media downloader powered by gallery-dl.

Uses only the Python standard library and shells out to ``gallery-dl`` (or
``python -m gallery_dl``) so it can run inside Docker or standalone Python
environments without optional TMD dependencies.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import math
import os
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

LIKES_URL = "https://x.com/i/history/likes"
VIDEO_EXTENSIONS = ("mp4", "m3u8", "webm")
_DOWNLOAD_MEDIA_EXTENSIONS = (
    ".mp4",
    ".m3u8",
    ".webm",
    ".mkv",
    ".mov",
    ".m4v",
    ".ts",
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".gif",
)
SUPPORTED_BROWSERS = ("firefox", "edge", "chrome", "brave")
_BROWSER_SPEC_RE = re.compile(
    r"^(?:firefox|edge|chrome|brave)(?:[/:+][A-Za-z0-9_.-]+)*$",
    re.I,
)
_DATE_INPUT_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?: (\d{2}:\d{2}))?$")
_TWEET_FILENAME_RE = re.compile(r"(\d{15,25})_(\d+)\.[A-Za-z0-9]{1,8}$")
_READABLE_AUTHOR_RE = re.compile(r"^\d{8}_([^_]+)_.+_\d{15,25}_\d+\.[A-Za-z0-9]{1,8}$")
_ABS_WIN_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
_TOKEN_INVALID_RE = re.compile(r"[\s\x00-\x1f\x7f]")

_VALID_PROXY_SCHEMES = {"http", "https", "socks4", "socks5", "socks5h"}
SQLITE_HEADER = b"SQLite format 3\x00"
MAX_ARCHIVE_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_LOG_LINES = 300
CSV_FIELDNAMES = [
    "文件",
    "推文ID",
    "发布日期",
    "作者",
    "昵称",
    "点赞数",
    "转发数",
    "观看数",
    "推文文字",
    "链接",
]

_AUTH_ERROR_PATTERNS = (
    re.compile(r"\bhttp(?:\s+error)?\s*(?:401|403)\b", re.I),
    re.compile(r"\b(?:401|403)\s+(?:unauthorized|forbidden)\b", re.I),
    re.compile(r"twitter\s*:\s*['\"]?(?:401|403)\b", re.I),
    re.compile(r"\bunauthorized\b", re.I),
    re.compile(r"\bforbidden\b", re.I),
    re.compile(r"could not authenticate", re.I),
    re.compile(r"not logged in", re.I),
    re.compile(r"login required", re.I),
    re.compile(r"invalid or expired.*(?:token|cookie)", re.I),
    re.compile(r"authentication(?:error| failed| required)", re.I),
    re.compile(r"unable to retrieve guest token", re.I),
    re.compile(r"account(?:\s+has\s+been)?\s+suspended", re.I),
    re.compile(r"unauthenticated", re.I),
    re.compile(r"auth_token.*(?:invalid|expired|missing)", re.I),
    re.compile(r"ct0.*(?:invalid|expired|missing)", re.I),
    re.compile(r"no valid cookies", re.I),
    re.compile(r"failed to load cookies", re.I),
    re.compile(r"未登录|Cookie\s*已?失效|认证失败", re.I),
)
_RATE_LIMIT_PATTERNS = (
    re.compile(r"\bhttp(?:\s+error)?\s*429\b", re.I),
    re.compile(r"\b429\s+too many requests\b", re.I),
    re.compile(r"too many requests", re.I),
    re.compile(r"rate[\s-]*limit(?:ed| exceeded)?", re.I),
)
_PROXY_ERROR_PATTERNS = (
    re.compile(r"\bproxyerror\b", re.I),
    re.compile(r"proxy\s+error", re.I),
    re.compile(r"cannot connect to proxy", re.I),
    re.compile(r"tunnel connection failed", re.I),
    re.compile(r"socks(?:4|5|5h)?://.*(?:refused|failed|error)", re.I),
    re.compile(r"pysocks", re.I),
    re.compile(r"missing dependencies for socks", re.I),
    re.compile(r"failed to establish a new connection", re.I),
)


class XLikesConfig:
    """Configuration for the built-in X Likes gallery-dl downloader."""

    def __init__(self):
        self.enable: bool = False
        self.download_dir: str = ""
        self.data_dir: str = "log/x_likes"
        self.cookies_file: str = "sessions/x_cookies.txt"
        self.cookies_from_browser: str = ""
        self.video_only: bool = True
        self.auto_sync_enable: bool = False
        self.auto_sync_interval_minutes: int = 120
        self.auto_sync_max_posts: int = 80
        self.sleep_request_min: float = 1.0
        self.sleep_request_max: float = 2.5
        self.archive_by_author: bool = True


def _to_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off", ""):
            return False
    return default


def _to_int(value: Any, default: int) -> int:
    try:
        if isinstance(value, bool):
            return int(value)
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default


def _to_optional_int(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        if isinstance(value, bool):
            return int(value)
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(str(value).strip()))
        except (TypeError, ValueError):
            return None


def _to_float(value: Any, default: float) -> float:
    try:
        parsed = float(str(value).strip())
        if not math.isfinite(parsed):
            return default
        return parsed
    except (TypeError, ValueError):
        return default


def _normalize_browser(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if _BROWSER_SPEC_RE.match(raw):
        parts = re.split(r"([/:+])", raw, maxsplit=1)
        parts[0] = parts[0].lower()
        return "".join(parts)
    return ""


def assign_x_likes_config(config: XLikesConfig, raw: dict) -> XLikesConfig:
    """Apply a raw ``x_likes`` config dict to ``config`` with bounds clamping."""
    if not isinstance(raw, dict):
        return config
    if "enable" in raw:
        config.enable = _to_bool(raw["enable"], config.enable)
    if raw.get("download_dir") is not None:
        config.download_dir = str(raw["download_dir"]).strip()
    if raw.get("data_dir") is not None:
        data_dir = str(raw["data_dir"]).strip()
        if data_dir:
            config.data_dir = data_dir
    if raw.get("cookies_file") is not None:
        cookies_file = str(raw["cookies_file"]).strip()
        if cookies_file:
            config.cookies_file = cookies_file
    if "cookies_from_browser" in raw and raw["cookies_from_browser"] is not None:
        config.cookies_from_browser = _normalize_browser(raw["cookies_from_browser"])
    if "video_only" in raw:
        config.video_only = _to_bool(raw["video_only"], config.video_only)
    if "auto_sync_enable" in raw:
        config.auto_sync_enable = _to_bool(
            raw["auto_sync_enable"], config.auto_sync_enable
        )
    if raw.get("auto_sync_interval_minutes") is not None:
        interval = _to_int(raw["auto_sync_interval_minutes"], 120)
        config.auto_sync_interval_minutes = max(5, min(1440, interval))
    if raw.get("auto_sync_max_posts") is not None:
        max_posts = _to_int(raw["auto_sync_max_posts"], 80)
        config.auto_sync_max_posts = max(0, min(10000, max_posts))
    if raw.get("sleep_request_min") is not None:
        smin = _to_float(raw["sleep_request_min"], 1.0)
        config.sleep_request_min = max(0.2, smin)
    else:
        config.sleep_request_min = max(0.2, _to_float(config.sleep_request_min, 1.0))
    if raw.get("sleep_request_max") is not None:
        smax = _to_float(raw["sleep_request_max"], max(2.5, config.sleep_request_min))
        config.sleep_request_max = max(config.sleep_request_min, smax)
    else:
        smax = _to_float(config.sleep_request_max, 2.5)
        config.sleep_request_max = max(config.sleep_request_min, smax)
    if "archive_by_author" in raw:
        config.archive_by_author = _to_bool(
            raw["archive_by_author"], config.archive_by_author
        )
    return config


def x_likes_config_to_dict(config: XLikesConfig) -> dict:
    """Serialize ``XLikesConfig`` to a plain JSON-safe dictionary."""
    return {
        "enable": bool(config.enable),
        "download_dir": str(config.download_dir or ""),
        "data_dir": str(config.data_dir or "log/x_likes"),
        "cookies_file": str(config.cookies_file or "sessions/x_cookies.txt"),
        "cookies_from_browser": str(config.cookies_from_browser or ""),
        "video_only": bool(config.video_only),
        "auto_sync_enable": bool(config.auto_sync_enable),
        "auto_sync_interval_minutes": int(config.auto_sync_interval_minutes),
        "auto_sync_max_posts": int(config.auto_sync_max_posts),
        "sleep_request_min": float(config.sleep_request_min),
        "sleep_request_max": float(config.sleep_request_max),
        "archive_by_author": bool(config.archive_by_author),
    }


def format_proxy_url(proxy: Optional[dict]) -> str:
    """Convert a TMD proxy dict into a URL string, or ``""`` if unconfigured."""
    if not isinstance(proxy, dict):
        return ""
    hostname = str(proxy.get("hostname") or "").strip()
    port = _to_optional_int(proxy.get("port"))
    if not hostname or port is None or port <= 0 or port > 65535:
        return ""
    scheme = str(proxy.get("scheme") or "http").strip().lower()
    if scheme not in _VALID_PROXY_SCHEMES:
        return ""
    if ":" in hostname and not (hostname.startswith("[") and hostname.endswith("]")):
        host_part = f"[{hostname}]"
    else:
        host_part = hostname
    username = str(proxy.get("username") or "")
    password = str(proxy.get("password") or "")
    auth = ""
    if username:
        user_enc = urllib.parse.quote(username, safe="")
        if password:
            pwd_enc = urllib.parse.quote(password, safe="")
            auth = f"{user_enc}:{pwd_enc}@"
        else:
            auth = f"{user_enc}@"
    return f"{scheme}://{auth}{host_part}:{port}"


# ---------------------------------------------------------------------------
# Module state
# ---------------------------------------------------------------------------

def _new_sync_state() -> dict:
    return {
        "running": False,
        "phase": "idle",
        "message": "就绪",
        "started_at": "",
        "finished_at": "",
        "last_exit_code": None,
        "scanned_posts": 0,
        "expected_files": 0,
        "downloaded": 0,
        "skipped": 0,
        "failed": 0,
        "rate_limited": False,
        "auth_error": False,
        "options": {},
        "logs": deque(maxlen=MAX_LOG_LINES),
    }


_lock = threading.RLock()
_config = XLikesConfig()
_proxy: Optional[dict] = None
_on_downloaded: Optional[Callable[[str, str, str], None]] = None
_on_auth_error: Optional[Callable[[str], None]] = None

_sync_state: dict = _new_sync_state()
_stop_event = threading.Event()
_active_proc: Optional[subprocess.Popen] = None
_sync_thread: Optional[threading.Thread] = None
_last_sync_ts: float = 0.0

_scheduler_stop = threading.Event()
_scheduler_thread: Optional[threading.Thread] = None
_scheduler_running = False


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _iso_from_ts(ts: float) -> str:
    if not ts or ts <= 0:
        return ""
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _resolve_config(config: Optional[XLikesConfig] = None) -> XLikesConfig:
    if config is not None:
        return config
    with _lock:
        return _config


def configure(
    config: Optional[XLikesConfig],
    *,
    proxy: Optional[dict] = None,
    on_downloaded: Optional[Callable[[str, str, str], None]] = None,
    on_auth_error: Optional[Callable[[str], None]] = None,
) -> None:
    """Configure global module settings, proxy, and integration callbacks."""
    global _config, _proxy, _on_downloaded, _on_auth_error
    with _lock:
        _config = config or XLikesConfig()
        _proxy = dict(proxy) if isinstance(proxy, dict) else None
        _on_downloaded = on_downloaded
        _on_auth_error = on_auth_error


def get_config() -> XLikesConfig:
    with _lock:
        return _config


def reset() -> None:
    """Stop background threads and clear in-memory state (primarily for tests)."""
    global _config, _proxy, _on_downloaded, _on_auth_error
    global _sync_state, _active_proc, _sync_thread, _last_sync_ts
    stop_scheduler()
    stop_sync()
    with _lock:
        thread = _sync_thread
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=3.0)
    with _lock:
        _config = XLikesConfig()
        _proxy = None
        _on_downloaded = None
        _on_auth_error = None
        _sync_state = _new_sync_state()
        _active_proc = None
        _sync_thread = None
        _last_sync_ts = 0.0
        _stop_event.clear()


# ---------------------------------------------------------------------------
# gallery-dl discovery and command construction
# ---------------------------------------------------------------------------

def get_gallery_dl_info() -> dict:
    """Probe available ``gallery-dl`` executable or module and its version."""
    candidates: List[List[str]] = []
    exe = shutil.which("gallery-dl")
    if exe:
        candidates.append([exe])
    candidates.append([sys.executable, "-m", "gallery_dl"])

    for cmd in candidates:
        try:
            proc = subprocess.run(
                cmd + ["--version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            if proc.returncode == 0:
                version = (proc.stdout or proc.stderr or "").strip().splitlines()
                ver_text = version[0].strip() if version else ""
                if ver_text:
                    return {
                        "available": True,
                        "version": ver_text,
                        "command": list(cmd),
                    }
        except (OSError, subprocess.SubprocessError):
            continue
    return {"available": False, "version": "", "command": []}


def build_gallery_dl_config(
    config: XLikesConfig,
    *,
    sleep_min: Optional[float] = None,
    sleep_max: Optional[float] = None,
) -> dict:
    """Build gallery-dl JSON config matching the verified PowerShell tool."""
    raw_min = config.sleep_request_min if sleep_min is None else sleep_min
    smin = max(0.2, _to_float(raw_min, 1.0))
    if sleep_max is None:
        raw_max = config.sleep_request_max
    else:
        raw_max = sleep_max
    smax = max(smin, _to_float(raw_max, max(2.5, smin)))
    return {
        "extractor": {
            "sleep-request": [round(smin, 3), round(smax, 3)],
            "twitter": {
                "videos": True,
                "previews": False,
                "retweets": False,
                "replies": False,
                "quoted": False,
                "transform": True,
                "filename": "{date:%Y%m%d}_{author[name]}_{content:.40}_{tweet_id}_{num}.{extension}",
            },
        },
        "downloader": {
            "retries": 5,
            "timeout": 30.0,
            "part": True,
        },
        "output": {
            "mode": "auto",
            "progress": True,
        },
    }


def _parse_date_expr(value: str, label: str = "日期") -> str:
    """Validate strictly ``YYYY-MM-DD`` or ``YYYY-MM-DD HH:MM`` and return Python expr."""
    text = str(value or "").strip()
    match = _DATE_INPUT_RE.match(text)
    if not match:
        raise ValueError(f"{label}格式无效：{text!r}（仅支持 YYYY-MM-DD 或 YYYY-MM-DD HH:MM）")
    date_part, time_part = match.group(1), match.group(2)
    try:
        if time_part:
            dt = datetime.strptime(f"{date_part} {time_part}", "%Y-%m-%d %H:%M")
        else:
            dt = datetime.strptime(date_part, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"{label}不是有效的日历时间：{text!r}") from exc
    if dt.hour == 0 and dt.minute == 0:
        return f"datetime({dt.year},{dt.month},{dt.day})"
    return f"datetime({dt.year},{dt.month},{dt.day},{dt.hour},{dt.minute})"


def build_gallery_dl_args(
    config: XLikesConfig,
    *,
    config_path: str,
    since: str = "",
    until: str = "",
    skip_posts: int = 0,
    max_posts: int = 0,
    video_only: Optional[bool] = None,
    fast_stop: bool = False,
    dump_json: bool = False,
    proxy_url: str = "",
) -> List[str]:
    """Build CLI arguments for gallery-dl aligned with the PowerShell scripts."""
    args: List[str] = [
        "--config-ignore",
        "--config",
        str(config_path),
        "--no-colors",
    ]
    download_dir = str(config.download_dir or "").strip()
    if download_dir:
        args.extend(["--directory", download_dir])

    args.extend(["--download-archive", str(archive_db_path(config))])

    cookie_path = Path(str(config.cookies_file or "").strip()) if config.cookies_file else None
    browser = _normalize_browser(config.cookies_from_browser)
    if cookie_path is not None and str(cookie_path) and cookie_path.is_file():
        args.extend(["--cookies", str(cookie_path)])
    elif browser:
        args.extend(["--cookies-from-browser", browser])

    clean_proxy = str(proxy_url or "").strip()
    if clean_proxy:
        args.extend(["--proxy", clean_proxy])

    since_clean = str(since or "").strip()
    until_clean = str(until or "").strip()
    conditions: List[str] = []
    since_expr = ""
    if since_clean:
        since_expr = _parse_date_expr(since_clean, "起始日期")
        conditions.append(f"date >= {since_expr}")
    if until_clean:
        until_expr = _parse_date_expr(until_clean, "截止日期")
        conditions.append(f"date <= {until_expr}")
    if conditions:
        post_filter = " and ".join(conditions)
        if fast_stop and since_expr:
            post_filter = f"abort() if date < {since_expr} else ({post_filter})"
        args.extend(["--post-filter", post_filter])

    skip_val = max(0, _to_int(skip_posts, 0))
    max_val = max(0, _to_int(max_posts, 0))
    if max_val > 0:
        args.extend(["--post-range", f"{skip_val + 1}-{skip_val + max_val}"])
    elif skip_val > 0:
        args.extend(["--post-range", f"{skip_val + 1}-"])

    use_video_only = bool(config.video_only) if video_only is None else bool(video_only)
    if use_video_only:
        args.extend(["--filter", "extension in ('mp4','m3u8','webm')"])

    if dump_json:
        args.append("--dump-json")

    args.append(LIKES_URL)
    return args


# ---------------------------------------------------------------------------
# Cookie management
# ---------------------------------------------------------------------------

def _atomic_write_text(path: Path, content: str, *, chmod_600: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fp:
            fp.write(content)
            fp.flush()
            try:
                os.fsync(fp.fileno())
            except OSError:
                pass
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    if chmod_600:
        try:
            os.chmod(path, 0o600)
        except (OSError, NotImplementedError):
            pass


def _parse_netscape_cookies(content: str) -> Dict[str, Any]:
    valid_lines = 0
    has_auth_token = False
    has_ct0 = False
    for raw_line in (content or "").splitlines():
        line = raw_line.strip("\r\n")
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#HttpOnly_"):
            line = stripped[len("#HttpOnly_"):]
        elif stripped.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain, name, value = parts[0].strip().lower(), parts[5].strip(), parts[6].strip()
        if not domain or not name:
            continue
        valid_lines += 1
        dom = domain.lstrip(".")
        if dom == "x.com" or dom.endswith(".x.com") or dom == "twitter.com" or dom.endswith(".twitter.com"):
            if name == "auth_token" and value:
                has_auth_token = True
            elif name == "ct0" and value:
                has_ct0 = True
    return {
        "valid_lines": valid_lines,
        "has_auth_token": has_auth_token,
        "has_ct0": has_ct0,
    }


def _cookies_path(config: XLikesConfig) -> Path:
    raw = str(config.cookies_file or "sessions/x_cookies.txt").strip()
    return Path(raw or "sessions/x_cookies.txt")


def get_cookie_status(config: Optional[XLikesConfig] = None) -> dict:
    """Return Cookie readiness and metadata without exposing secret values."""
    cfg = _resolve_config(config)
    path = _cookies_path(cfg)
    browser_mode = _normalize_browser(cfg.cookies_from_browser)
    exists = path.is_file()
    size = 0
    updated_at = ""
    has_auth_token = False
    has_ct0 = False
    if exists:
        try:
            st = path.stat()
            size = int(st.st_size)
            updated_at = _iso_from_ts(st.st_mtime)
            content = path.read_text(encoding="utf-8", errors="replace")
            parsed = _parse_netscape_cookies(content)
            has_auth_token = parsed["has_auth_token"]
            has_ct0 = parsed["has_ct0"]
        except OSError:
            exists = False

    if exists:
        source = "file"
        ready = bool(has_auth_token and has_ct0)
    elif browser_mode:
        source = "browser"
        ready = True
    else:
        source = "none"
        ready = False

    return {
        "exists": exists,
        "path": str(path),
        "size": size,
        "updated_at": updated_at,
        "has_auth_token": has_auth_token,
        "has_ct0": has_ct0,
        "browser_mode": browser_mode,
        "source": source,
        "ready": ready,
    }


def save_cookies_from_tokens(
    auth_token: str,
    ct0: str,
    config: Optional[XLikesConfig] = None,
) -> dict:
    """Generate and atomically persist a Netscape cookie file from X tokens."""
    cfg = _resolve_config(config)
    token_val = str(auth_token or "").strip()
    ct0_val = str(ct0 or "").strip()
    if not token_val or not ct0_val:
        return {"ok": False, "message": "auth_token 和 ct0 均不能为空"}
    if _TOKEN_INVALID_RE.search(token_val) or _TOKEN_INVALID_RE.search(ct0_val):
        return {"ok": False, "message": "auth_token 或 ct0 包含非法空白或控制字符"}

    expires = int(time.time()) + 365 * 86400
    lines = [
        "# Netscape HTTP Cookie File",
        "# Generated for X Likes gallery-dl integration",
        f".x.com\tTRUE\t/\tTRUE\t{expires}\tauth_token\t{token_val}",
        f".x.com\tTRUE\t/\tTRUE\t{expires}\tct0\t{ct0_val}",
        f".twitter.com\tTRUE\t/\tTRUE\t{expires}\tauth_token\t{token_val}",
        f".twitter.com\tTRUE\t/\tTRUE\t{expires}\tct0\t{ct0_val}",
        "",
    ]
    path = _cookies_path(cfg)
    _atomic_write_text(path, "\n".join(lines), chmod_600=True)
    return {
        "ok": True,
        "message": "已保存 X 登录 Cookie",
        "status": get_cookie_status(cfg),
    }


def save_cookies_txt(content: str, config: Optional[XLikesConfig] = None) -> dict:
    """Validate and atomically persist a Netscape HTTP Cookie File."""
    cfg = _resolve_config(config)
    text = str(content or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return {"ok": False, "message": "Cookie 文件内容为空"}
    parsed = _parse_netscape_cookies(text)
    if parsed["valid_lines"] == 0:
        return {
            "ok": False,
            "message": "未检测到有效的 Netscape Cookie 行（请导出标准 cookies.txt 格式）",
        }
    missing = []
    if not parsed["has_auth_token"]:
        missing.append("auth_token")
    if not parsed["has_ct0"]:
        missing.append("ct0")
    if missing:
        return {
            "ok": False,
            "message": f"Cookie 文件缺少必要字段：{', '.join(missing)}（请确认已在 x.com 登录后再导出）",
        }
    first_nonempty = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    if not first_nonempty.startswith("# Netscape HTTP Cookie File"):
        text = "# Netscape HTTP Cookie File\n" + text
    if not text.endswith("\n"):
        text += "\n"
    path = _cookies_path(cfg)
    _atomic_write_text(path, text, chmod_600=True)
    return {
        "ok": True,
        "message": "已导入 X Cookie 文件",
        "status": get_cookie_status(cfg),
    }


def clear_cookies(config: Optional[XLikesConfig] = None) -> dict:
    """Delete the configured Cookie file if it exists."""
    cfg = _resolve_config(config)
    path = _cookies_path(cfg)
    removed = False
    if path.is_file():
        path.unlink()
        removed = True
    return {
        "ok": True,
        "removed": removed,
        "message": "已清除 X Cookie 文件" if removed else "Cookie 文件不存在",
        "status": get_cookie_status(cfg),
    }


def _classify_error_text(text: str) -> Optional[str]:
    if not text:
        return None
    for pat in _AUTH_ERROR_PATTERNS:
        if pat.search(text):
            return "auth"
    for pat in _RATE_LIMIT_PATTERNS:
        if pat.search(text):
            return "rate_limit"
    for pat in _PROXY_ERROR_PATTERNS:
        if pat.search(text):
            return "proxy"
    return None


def _build_subprocess_env() -> dict:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _write_temp_gd_config(
    config: XLikesConfig,
    *,
    sleep_min: Optional[float] = None,
    sleep_max: Optional[float] = None,
) -> str:
    payload = build_gallery_dl_config(config, sleep_min=sleep_min, sleep_max=sleep_max)
    fd, path = tempfile.mkstemp(prefix="x_likes_gd_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            json.dump(payload, fp, ensure_ascii=False, indent=2)
    except Exception:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    return path


def _safe_unlink(path: Optional[str]) -> None:
    if not path:
        return
    try:
        os.unlink(path)
    except OSError:
        pass


def _parse_dump_json(raw_text: str) -> List[Any]:
    text = (raw_text or "").strip()
    if not text:
        return []
    try:
        data = json.loads(text)
        if isinstance(data, list):
            return data
        return []
    except json.JSONDecodeError:
        entries: List[Any] = []
        for line in text.splitlines():
            s = line.strip()
            if not s or not s.startswith("["):
                continue
            try:
                item = json.loads(s)
                if isinstance(item, list):
                    entries.append(item)
            except json.JSONDecodeError:
                continue
        return entries


def test_cookies(
    config: Optional[XLikesConfig] = None,
    proxy_url: str = "",
    *,
    runner: Optional[Callable[..., Any]] = None,
) -> dict:
    """Run a lightweight ``--post-range 1-1 --dump-json`` probe to verify login state."""
    cfg = _resolve_config(config)
    status = get_cookie_status(cfg)
    if not status["ready"]:
        if status["exists"]:
            msg = "Cookie 文件缺少 auth_token 或 ct0，请重新导入后再测试"
        else:
            msg = "尚未配置 X Cookie（请上传 cookies.txt、填写 auth_token + ct0，或配置浏览器模式）"
        return {"ok": False, "code": "no_cookie", "message": msg, "status": status}

    with _lock:
        default_proxy = format_proxy_url(_proxy)
    effective_proxy = str(proxy_url or "").strip() or default_proxy

    if runner is None:
        info = get_gallery_dl_info()
        if not info["available"]:
            return {
                "ok": False,
                "code": "missing_gallery_dl",
                "message": "未检测到 gallery-dl，请先安装 gallery-dl>=1.32.0",
                "status": status,
            }
        gd_cmd = info["command"]
        exec_fn = subprocess.run
    else:
        gd_cmd = ["gallery-dl"]
        exec_fn = runner

    tmp_cfg = _write_temp_gd_config(cfg, sleep_min=0.2, sleep_max=0.2)
    try:
        args = build_gallery_dl_args(
            cfg,
            config_path=tmp_cfg,
            skip_posts=0,
            max_posts=1,
            video_only=False,
            dump_json=True,
            proxy_url=effective_proxy,
        )
        try:
            proc = exec_fn(
                gd_cmd + args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                env=_build_subprocess_env(),
            )
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "code": "timeout",
                "message": "检测 X 登录态超时（请检查网络或代理配置）",
                "status": status,
            }
        except OSError as exc:
            return {
                "ok": False,
                "code": "exec_error",
                "message": f"无法启动 gallery-dl：{exc}",
                "status": status,
            }
    finally:
        _safe_unlink(tmp_cfg)

    rc = getattr(proc, "returncode", 1)
    stdout_text = getattr(proc, "stdout", "") or ""
    stderr_text = getattr(proc, "stderr", "") or ""
    diag = stderr_text if rc == 0 else f"{stderr_text}\n{stdout_text}"
    err_kind = _classify_error_text(diag)

    if rc != 0:
        if err_kind == "auth":
            return {
                "ok": False,
                "code": "auth_error",
                "message": "X Cookie 已失效或未登录（401/403），请重新导出最新 Cookie",
                "detail": diag.strip()[:400],
                "status": status,
            }
        if err_kind == "rate_limit":
            return {
                "ok": False,
                "code": "rate_limit",
                "message": "触发 X 接口限速（429），请等待几分钟后重试",
                "detail": diag.strip()[:400],
                "status": status,
            }
        if err_kind == "proxy":
            return {
                "ok": False,
                "code": "proxy_error",
                "message": "代理连接失败，请检查代理地址、端口或 SOCKS 依赖",
                "detail": diag.strip()[:400],
                "status": status,
            }
        return {
            "ok": False,
            "code": "failed",
            "message": f"检测失败（退出码 {rc}）：{(stderr_text or stdout_text).strip()[:200]}",
            "detail": diag.strip()[:400],
            "status": status,
        }

    entries = _parse_dump_json(stdout_text)
    if not entries and err_kind == "auth":
        return {
            "ok": False,
            "code": "auth_error",
            "message": "X Cookie 已失效或未登录（401/403），请重新导出最新 Cookie",
            "detail": stderr_text.strip()[:400],
            "status": status,
        }
    posts = sum(1 for e in entries if isinstance(e, list) and e and e[0] == 2)
    return {
        "ok": True,
        "code": "ok",
        "posts": posts,
        "message": f"X Cookie 有效（成功读取 {posts} 条点赞记录）",
        "status": status,
    }


# ---------------------------------------------------------------------------
# Deduplication archive (compatible with gallery-dl WITHOUT ROWID schema)
# ---------------------------------------------------------------------------

def archive_db_path(config: Optional[XLikesConfig] = None) -> Path:
    cfg = _resolve_config(config)
    return Path(str(cfg.data_dir or "log/x_likes")) / "archive.sqlite3"


def _ensure_archive_schema(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS archive (entry TEXT PRIMARY KEY) WITHOUT ROWID")


def _sqlite_ro_uri(path: Path) -> str:
    return path.resolve().as_uri() + "?mode=ro"


def get_archive_stats(config: Optional[XLikesConfig] = None) -> dict:
    """Return path, existence, entry count, and byte size for ``archive.sqlite3``."""
    path = archive_db_path(config)
    if not path.is_file():
        return {"path": str(path), "exists": False, "count": 0, "size_bytes": 0}
    size_bytes = 0
    count = 0
    try:
        size_bytes = int(path.stat().st_size)
        conn = sqlite3.connect(_sqlite_ro_uri(path), uri=True, timeout=10)
        try:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive'"
            ).fetchone()
            if row:
                count = int(conn.execute("SELECT COUNT(*) FROM archive").fetchone()[0])
        finally:
            conn.close()
    except (OSError, sqlite3.Error):
        pass
    return {"path": str(path), "exists": True, "count": count, "size_bytes": size_bytes}


def import_archive_sqlite(
    source_path: str | Path,
    config: Optional[XLikesConfig] = None,
) -> dict:
    """Merge entries from an existing gallery-dl archive SQLite database (read-only)."""
    cfg = _resolve_config(config)
    src = Path(source_path)
    if not src.is_file():
        return {
            "ok": False,
            "imported": 0,
            "skipped": 0,
            "total": get_archive_stats(cfg)["count"],
            "message": f"找不到去重库文件：{src}",
        }

    dst = archive_db_path(cfg)
    if dst.exists():
        try:
            if src.resolve() == dst.resolve():
                total = get_archive_stats(cfg)["count"]
                return {
                    "ok": False,
                    "imported": 0,
                    "skipped": 0,
                    "total": total,
                    "message": "源去重库与目标去重库是同一文件，无需导入",
                }
        except OSError:
            pass

    src_conn: Optional[sqlite3.Connection] = None
    try:
        src_conn = sqlite3.connect(_sqlite_ro_uri(src), uri=True, timeout=10)
        table_row = src_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive'"
        ).fetchone()
        if not table_row:
            return {
                "ok": False,
                "imported": 0,
                "skipped": 0,
                "total": get_archive_stats(cfg)["count"],
                "message": "无效的去重库：缺少 archive 表",
            }
        cols = [r[1] for r in src_conn.execute("PRAGMA table_info(archive)").fetchall()]
        if "entry" not in cols:
            return {
                "ok": False,
                "imported": 0,
                "skipped": 0,
                "total": get_archive_stats(cfg)["count"],
                "message": "无效的去重库：archive 表缺少 entry 列",
            }
        rows = src_conn.execute(
            "SELECT entry FROM archive WHERE entry IS NOT NULL AND entry != ''"
        ).fetchall()
    except sqlite3.Error as exc:
        return {
            "ok": False,
            "imported": 0,
            "skipped": 0,
            "total": get_archive_stats(cfg)["count"],
            "message": f"无法读取源去重库：{exc}",
        }
    finally:
        if src_conn is not None:
            src_conn.close()

    entries = [(str(r[0]),) for r in rows if str(r[0] or "").strip()]
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst_conn = sqlite3.connect(str(dst), timeout=30)
    try:
        _ensure_archive_schema(dst_conn)
        before = int(dst_conn.execute("SELECT COUNT(*) FROM archive").fetchone()[0])
        with dst_conn:
            dst_conn.executemany(
                "INSERT OR IGNORE INTO archive (entry) VALUES (?)",
                entries,
            )
        after = int(dst_conn.execute("SELECT COUNT(*) FROM archive").fetchone()[0])
    finally:
        dst_conn.close()

    imported = after - before
    skipped = max(0, len(entries) - imported)
    return {
        "ok": True,
        "imported": imported,
        "skipped": skipped,
        "total": after,
        "message": f"导入完成：新增 {imported} 条，跳过重复 {skipped} 条，当前共 {after} 条",
    }


def import_archive_bytes(
    raw_bytes: bytes,
    config: Optional[XLikesConfig] = None,
) -> dict:
    """Validate SQLite bytes (size & header) and merge into ``archive.sqlite3``."""
    cfg = _resolve_config(config)
    if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) == 0:
        return {
            "ok": False,
            "imported": 0,
            "skipped": 0,
            "total": get_archive_stats(cfg)["count"],
            "message": "上传的去重库文件为空",
        }
    if len(raw_bytes) > MAX_ARCHIVE_UPLOAD_BYTES:
        return {
            "ok": False,
            "imported": 0,
            "skipped": 0,
            "total": get_archive_stats(cfg)["count"],
            "message": "去重库文件过大（上限 50 MiB）",
        }
    if bytes(raw_bytes[: len(SQLITE_HEADER)]) != SQLITE_HEADER:
        return {
            "ok": False,
            "imported": 0,
            "skipped": 0,
            "total": get_archive_stats(cfg)["count"],
            "message": "无效的文件格式：不是合法的 SQLite 3 数据库文件",
        }
    fd, tmp_name = tempfile.mkstemp(prefix="x_likes_archive_", suffix=".sqlite3")
    try:
        with os.fdopen(fd, "wb") as fp:
            fp.write(raw_bytes)
        return import_archive_sqlite(tmp_name, config=cfg)
    finally:
        _safe_unlink(tmp_name)


# ---------------------------------------------------------------------------
# Tweet metadata store, NFO lookup, and CSV export
# ---------------------------------------------------------------------------

def tweets_db_path(config: Optional[XLikesConfig] = None) -> Path:
    cfg = _resolve_config(config)
    return Path(str(cfg.data_dir or "log/x_likes")) / "tweets.sqlite3"


def _open_tweets_db(config: Optional[XLikesConfig] = None) -> sqlite3.Connection:
    path = tweets_db_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tweets (
            tweet_id TEXT PRIMARY KEY,
            author TEXT,
            nick TEXT,
            date TEXT,
            content TEXT,
            favorite_count INTEGER,
            retweet_count INTEGER,
            view_count INTEGER,
            url TEXT,
            updated_at TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS media_files (
            tweet_id TEXT,
            num TEXT,
            filename TEXT,
            file_path TEXT,
            extension TEXT,
            updated_at TEXT,
            PRIMARY KEY (tweet_id, num)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_media_files_filename ON media_files(filename)"
    )
    return conn


def _extract_tweet_fields(meta: dict) -> Optional[dict]:
    tweet_id = str(meta.get("tweet_id") or "").strip()
    if not tweet_id:
        return None
    author_obj = meta.get("author") if isinstance(meta.get("author"), dict) else {}
    user_obj = meta.get("user") if isinstance(meta.get("user"), dict) else {}
    raw_user = meta.get("user") if isinstance(meta.get("user"), str) else ""
    author = str(author_obj.get("name") or user_obj.get("name") or raw_user or "").strip()
    nick = str(author_obj.get("nick") or user_obj.get("nick") or "").strip()
    date = str(meta.get("date") or "").strip()
    content = str(meta.get("content") or "").strip()
    fav = _to_optional_int(meta.get("favorite_count"))
    rt = _to_optional_int(meta.get("retweet_count"))
    views = _to_optional_int(meta.get("view_count"))
    url = (
        f"https://x.com/{author}/status/{tweet_id}"
        if author
        else f"https://x.com/i/web/status/{tweet_id}"
    )
    return {
        "tweet_id": tweet_id,
        "author": author,
        "nick": nick,
        "date": date,
        "content": content,
        "favorite_count": fav,
        "retweet_count": rt,
        "view_count": views,
        "url": url,
    }


def _upsert_tweet(conn: sqlite3.Connection, fields: dict, now: str) -> None:
    conn.execute(
        """
        INSERT INTO tweets (
            tweet_id, author, nick, date, content,
            favorite_count, retweet_count, view_count, url, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(tweet_id) DO UPDATE SET
            author = COALESCE(NULLIF(excluded.author, ''), tweets.author),
            nick = COALESCE(NULLIF(excluded.nick, ''), tweets.nick),
            date = COALESCE(NULLIF(excluded.date, ''), tweets.date),
            content = COALESCE(NULLIF(excluded.content, ''), tweets.content),
            favorite_count = COALESCE(excluded.favorite_count, tweets.favorite_count),
            retweet_count = COALESCE(excluded.retweet_count, tweets.retweet_count),
            view_count = COALESCE(excluded.view_count, tweets.view_count),
            url = COALESCE(NULLIF(excluded.url, ''), tweets.url),
            updated_at = excluded.updated_at
        """,
        (
            fields["tweet_id"],
            fields["author"],
            fields["nick"],
            fields["date"],
            fields["content"],
            fields["favorite_count"],
            fields["retweet_count"],
            fields["view_count"],
            fields["url"],
            now,
        ),
    )


def _upsert_media(
    conn: sqlite3.Connection,
    tweet_id: str,
    num: str,
    filename: str,
    file_path: str,
    extension: str,
    now: str,
) -> None:
    conn.execute(
        """
        INSERT INTO media_files (
            tweet_id, num, filename, file_path, extension, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(tweet_id, num) DO UPDATE SET
            filename = COALESCE(NULLIF(excluded.filename, ''), media_files.filename),
            file_path = COALESCE(NULLIF(excluded.file_path, ''), media_files.file_path),
            extension = COALESCE(NULLIF(excluded.extension, ''), media_files.extension),
            updated_at = excluded.updated_at
        """,
        (tweet_id, num, filename, file_path, extension, now),
    )


def record_dump_json_entries(
    entries: list,
    config: Optional[XLikesConfig] = None,
) -> int:
    """Persist gallery-dl ``--dump-json`` tweet and media entries into ``tweets.sqlite3``."""
    if not isinstance(entries, list) or not entries:
        return 0
    now = _now_iso()
    recorded_tweets = set()
    conn = _open_tweets_db(config)
    try:
        with conn:
            for entry in entries:
                if not isinstance(entry, (list, tuple)) or len(entry) < 2:
                    continue
                kind = entry[0]
                meta = entry[-1]
                if not isinstance(meta, dict):
                    continue
                fields = _extract_tweet_fields(meta)
                if fields is None:
                    continue
                if kind == 2:
                    _upsert_tweet(conn, fields, now)
                    recorded_tweets.add(fields["tweet_id"])
                elif kind == 3:
                    _upsert_tweet(conn, fields, now)
                    recorded_tweets.add(fields["tweet_id"])
                    num = str(meta.get("num") if meta.get("num") is not None else "1").strip() or "1"
                    ext = str(meta.get("extension") or "").strip().lstrip(".").lower()
                    filename = str(meta.get("filename") or "").strip()
                    if filename and ext and not filename.lower().endswith(f".{ext}"):
                        filename = f"{filename}.{ext}"
                    file_path = str(meta.get("_path") or "").strip()
                    _upsert_media(
                        conn,
                        fields["tweet_id"],
                        num,
                        filename,
                        file_path,
                        ext,
                        now,
                    )
    finally:
        conn.close()
    return len(recorded_tweets)


def parse_tweet_id_from_filename(name: str) -> Optional[Tuple[str, str]]:
    """Extract ``(tweet_id, num)`` from numeric or readable gallery-dl filenames."""
    base = os.path.basename(str(name or ""))
    match = _TWEET_FILENAME_RE.search(base)
    if not match:
        return None
    return match.group(1), match.group(2)


def _infer_author_from_filename(name: str) -> str:
    base = os.path.basename(str(name or ""))
    match = _READABLE_AUTHOR_RE.match(base)
    if match:
        return match.group(1).strip()
    return ""


def _record_downloaded_media_file(
    file_path: str,
    config: Optional[XLikesConfig] = None,
) -> None:
    p = Path(file_path)
    parsed = parse_tweet_id_from_filename(p.name)
    if not parsed:
        return
    tid, num = parsed
    ext = p.suffix.lstrip(".").lower()
    now = _now_iso()
    conn = _open_tweets_db(config)
    try:
        with conn:
            _upsert_media(conn, tid, num, p.name, str(p), ext, now)
    finally:
        conn.close()


def lookup_tweet_for_path(
    path: Path | str,
    config: Optional[XLikesConfig] = None,
) -> Optional[dict]:
    """Look up tweet metadata for a downloaded file by tweet ID, then filename."""
    db_path = tweets_db_path(config)
    if not db_path.is_file():
        return None
    p = Path(path)
    basename = p.name
    stem = p.stem
    parsed = parse_tweet_id_from_filename(basename)
    conn = sqlite3.connect(_sqlite_ro_uri(db_path), uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        row = None
        if parsed:
            tid, num = parsed
            row = conn.execute(
                """
                SELECT t.*, m.num AS media_num, m.filename AS media_filename,
                       m.file_path AS media_file_path, m.extension AS media_extension
                FROM tweets t
                LEFT JOIN media_files m ON m.tweet_id = t.tweet_id AND m.num = ?
                WHERE t.tweet_id = ?
                """,
                (num, tid),
            ).fetchone()
        if row is None:
            row = conn.execute(
                """
                SELECT t.*, m.num AS media_num, m.filename AS media_filename,
                       m.file_path AS media_file_path, m.extension AS media_extension
                FROM media_files m
                JOIN tweets t ON t.tweet_id = m.tweet_id
                WHERE m.filename = ? OR m.filename = ? OR m.file_path = ?
                LIMIT 1
                """,
                (basename, stem, str(p)),
            ).fetchone()
        if row is None:
            return None
        return dict(row)
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def lookup_nfo_metadata(
    path: Path | str,
    config: Optional[XLikesConfig] = None,
) -> Optional[dict]:
    """Return NFO-ready metadata dict compatible with ``module.peach.tag_cleaner``."""
    tweet = lookup_tweet_for_path(path, config=config)
    if tweet is None:
        return None
    author = str(tweet.get("author") or "").strip()
    content = str(tweet.get("content") or "").strip()
    fav = tweet.get("favorite_count")
    rt = tweet.get("retweet_count")
    views = tweet.get("view_count")
    url = str(tweet.get("url") or "").strip()

    parts: List[str] = []
    if content:
        parts.append(content)
    stat_items: List[str] = []
    if fav is not None:
        stat_items.append(f"点赞 {fav}")
    if rt is not None:
        stat_items.append(f"转发 {rt}")
    if views is not None:
        stat_items.append(f"观看 {views}")
    if stat_items:
        parts.append(" / ".join(stat_items))
    if url:
        parts.append(url)

    studio = f"@{author}" if author else "X"
    tags: List[str] = []
    if author:
        tags.append(f"作者/@{author}")
    tags.append("来源/X")
    return {
        "plot": "\n".join(parts),
        "studio": studio,
        "tags": tags,
    }


def list_tweets(
    config: Optional[XLikesConfig] = None,
    limit: int = 100,
    offset: int = 0,
    q: str = "",
) -> dict:
    """List stored tweets with optional search filter and pagination."""
    lim = max(1, min(500, _to_int(limit, 100)))
    off = max(0, _to_int(offset, 0))
    db_path = tweets_db_path(config)
    if not db_path.is_file():
        return {"items": [], "total": 0, "limit": lim, "offset": off}

    query_text = str(q or "").strip()
    where_sql = ""
    params: List[Any] = []
    if query_text:
        like = f"%{query_text}%"
        where_sql = (
            "WHERE t.tweet_id LIKE ? OR t.author LIKE ? "
            "OR t.nick LIKE ? OR t.content LIKE ?"
        )
        params.extend([like, like, like, like])

    conn = sqlite3.connect(_sqlite_ro_uri(db_path), uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        total = int(
            conn.execute(f"SELECT COUNT(*) FROM tweets t {where_sql}", params).fetchone()[0]
        )
        rows = conn.execute(
            f"""
            SELECT t.*,
                   (SELECT m.filename FROM media_files m WHERE m.tweet_id = t.tweet_id ORDER BY m.num LIMIT 1) AS filename,
                   (SELECT m.file_path FROM media_files m WHERE m.tweet_id = t.tweet_id ORDER BY m.num LIMIT 1) AS file_path,
                   (SELECT m.extension FROM media_files m WHERE m.tweet_id = t.tweet_id ORDER BY m.num LIMIT 1) AS extension
            FROM tweets t
            {where_sql}
            ORDER BY t.date DESC, t.tweet_id DESC
            LIMIT ? OFFSET ?
            """,
            params + [lim, off],
        ).fetchall()
        return {
            "items": [dict(r) for r in rows],
            "total": total,
            "limit": lim,
            "offset": off,
        }
    except sqlite3.Error:
        return {"items": [], "total": 0, "limit": lim, "offset": off}
    finally:
        conn.close()


def export_tweets_csv(config: Optional[XLikesConfig] = None) -> str:
    """Export recorded tweets and media filenames as a UTF-8 BOM CSV string."""
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.DictWriter(buf, fieldnames=CSV_FIELDNAMES)
    writer.writeheader()

    db_path = tweets_db_path(config)
    if not db_path.is_file():
        return buf.getvalue()

    conn = sqlite3.connect(_sqlite_ro_uri(db_path), uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT COALESCE(m.filename, '') AS filename,
                   t.tweet_id,
                   t.date,
                   t.author,
                   t.nick,
                   t.favorite_count,
                   t.retweet_count,
                   t.view_count,
                   t.content,
                   t.url
            FROM tweets t
            LEFT JOIN media_files m ON m.tweet_id = t.tweet_id
            ORDER BY t.date DESC, t.tweet_id DESC, m.num ASC
            """
        ).fetchall()
        for r in rows:
            content = str(r["content"] or "").replace("\r", " ").replace("\n", " ")
            writer.writerow(
                {
                    "文件": r["filename"] or "",
                    "推文ID": r["tweet_id"] or "",
                    "发布日期": r["date"] or "",
                    "作者": r["author"] or "",
                    "昵称": r["nick"] or "",
                    "点赞数": "" if r["favorite_count"] is None else r["favorite_count"],
                    "转发数": "" if r["retweet_count"] is None else r["retweet_count"],
                    "观看数": "" if r["view_count"] is None else r["view_count"],
                    "推文文字": content,
                    "链接": r["url"] or "",
                }
            )
    except sqlite3.Error:
        pass
    finally:
        conn.close()
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Sync execution & scheduler
# ---------------------------------------------------------------------------

def _append_log(line: str) -> None:
    text = str(line or "").strip()
    if not text:
        return
    with _lock:
        _sync_state["logs"].append(text)


def _extract_downloaded_path(line: str, download_dir: str) -> Optional[str]:
    text = str(line or "").strip()
    if not text or text.startswith("#") or text.startswith("["):
        return None
    if text.startswith("* "):
        text = text[2:].strip()
    if not text:
        return None

    low = text.lower()
    if not low.endswith(_DOWNLOAD_MEDIA_EXTENSIONS):
        return None

    candidate: Optional[str] = None
    if _ABS_WIN_PATH_RE.match(text) or text.startswith("/"):
        candidate = text
    elif download_dir:
        candidate = os.path.join(download_dir, text)
    if candidate and os.path.isfile(candidate):
        return candidate
    return None


def _count_expected_files(entries: List[Any], video_only: bool) -> Tuple[int, int]:
    posts = 0
    files = 0
    for entry in entries:
        if not isinstance(entry, (list, tuple)) or len(entry) < 2:
            continue
        if entry[0] == 2:
            posts += 1
        elif entry[0] == 3 and isinstance(entry[-1], dict):
            ext = str(entry[-1].get("extension") or "").strip().lstrip(".").lower()
            if not video_only or ext in VIDEO_EXTENSIONS:
                files += 1
    return posts, files


def _terminate_proc(proc: Optional[subprocess.Popen]) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
    except OSError:
        return
    try:
        proc.terminate()
    except OSError:
        return
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        try:
            if proc.poll() is not None:
                return
        except OSError:
            return
        time.sleep(0.05)
    try:
        proc.kill()
    except OSError:
        pass


def _reader_thread(stream: Any, tag: str, out_q: queue.Queue) -> None:
    try:
        for raw_line in iter(stream.readline, ""):
            out_q.put((tag, raw_line))
    except Exception:
        pass
    finally:
        out_q.put((tag, None))


def _run_sync_worker(
    cfg: XLikesConfig,
    opts: dict,
    gd_cmd: List[str],
    proxy_url: str,
    on_downloaded: Optional[Callable[[str, str, str], None]],
    on_auth_error: Optional[Callable[[str], None]],
) -> None:
    global _active_proc
    auth_alerted = False
    auth_detail = ""
    rate_limited = False
    proxy_error = False
    last_rc: Optional[int] = None
    seen_downloaded: set[str] = set()

    def _notify_auth(detail: str) -> None:
        nonlocal auth_alerted, auth_detail
        auth_detail = detail
        with _lock:
            _sync_state["auth_error"] = True
        if not auth_alerted and on_auth_error is not None:
            auth_alerted = True
            try:
                on_auth_error(detail)
            except Exception:
                logger.exception("x_likes on_auth_error callback failed")

    try:
        os.makedirs(cfg.download_dir, exist_ok=True)
        os.makedirs(cfg.data_dir, exist_ok=True)

        since = opts["since"]
        until = opts["until"]
        skip_posts = opts["skip_posts"]
        max_posts = opts["max_posts"]
        video_only = opts["video_only"]
        fast_stop = opts["fast_stop"]
        scan_first = opts["scan_first"]

        # Stage 1: scan metadata via --dump-json
        if scan_first and not _stop_event.is_set():
            with _lock:
                _sync_state["phase"] = "scanning"
                _sync_state["message"] = "第 1 步：正在扫描点赞列表与推文元数据…"
            _append_log("[扫描] 开始扫描范围内的 X 点赞推文…")
            scan_cfg_path = _write_temp_gd_config(cfg, sleep_min=0.2, sleep_max=0.2)
            try:
                scan_args = build_gallery_dl_args(
                    cfg,
                    config_path=scan_cfg_path,
                    since=since,
                    until=until,
                    skip_posts=skip_posts,
                    max_posts=max_posts,
                    video_only=video_only,
                    fast_stop=fast_stop,
                    dump_json=True,
                    proxy_url=proxy_url,
                )
                proc = subprocess.Popen(
                    gd_cmd + scan_args,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=_build_subprocess_env(),
                )
                with _lock:
                    _active_proc = proc
                stdout_text, stderr_text = proc.communicate()
                last_rc = proc.returncode
                with _lock:
                    _active_proc = None

                if _stop_event.is_set():
                    with _lock:
                        _sync_state["phase"] = "stopped"
                        _sync_state["message"] = "已手动停止"
                        _sync_state["last_exit_code"] = last_rc
                    _append_log("--- 已手动停止 ---")
                    return

                for seg in (stderr_text or "").splitlines():
                    t = seg.strip()
                    if t:
                        _append_log(t)

                diag = stderr_text if last_rc == 0 else f"{stderr_text}\n{stdout_text}"
                err_kind = _classify_error_text(diag)
                if err_kind == "auth":
                    msg = "X Cookie 已失效或未登录（401/403），请重新更新 Cookie"
                    _append_log(f"[认证错误] {msg}")
                    _notify_auth(msg)
                    with _lock:
                        _sync_state["phase"] = "error"
                        _sync_state["message"] = msg
                        _sync_state["last_exit_code"] = last_rc
                    return
                if err_kind == "rate_limit":
                    rate_limited = True
                    with _lock:
                        _sync_state["rate_limited"] = True
                    _append_log("[限速提示] 扫描阶段触发 X 限速（429），建议稍后重试")
                elif err_kind == "proxy":
                    proxy_error = True
                    _append_log("[代理错误] 代理连接失败，请检查代理设置")

                entries = _parse_dump_json(stdout_text)
                posts_cnt, files_cnt = _count_expected_files(entries, video_only)
                if entries:
                    record_dump_json_entries(entries, config=cfg)
                with _lock:
                    _sync_state["scanned_posts"] = posts_cnt
                    _sync_state["expected_files"] = files_cnt
                _append_log(f"扫描完成：范围内 {posts_cnt} 条推文，预计 {files_cnt} 个文件")

                if last_rc != 0 and not entries:
                    msg = (
                        "触发 X 限速（429），请稍后重试"
                        if rate_limited
                        else (
                            "代理连接失败，请检查代理配置"
                            if proxy_error
                            else f"扫描阶段失败（退出码 {last_rc}）"
                        )
                    )
                    with _lock:
                        _sync_state["phase"] = "error"
                        _sync_state["message"] = msg
                        _sync_state["last_exit_code"] = last_rc
                    return
            finally:
                with _lock:
                    _active_proc = None
                _safe_unlink(scan_cfg_path)

        if _stop_event.is_set():
            with _lock:
                _sync_state["phase"] = "stopped"
                _sync_state["message"] = "已手动停止"
            _append_log("--- 已手动停止 ---")
            return

        # Stage 2: download media files
        with _lock:
            _sync_state["phase"] = "downloading"
            _sync_state["message"] = "第 2 步：正在下载…"
        _append_log("[下载] 开始调用 gallery-dl 下载…")

        dl_cfg_path = _write_temp_gd_config(
            cfg,
            sleep_min=cfg.sleep_request_min,
            sleep_max=cfg.sleep_request_max,
        )
        try:
            dl_args = build_gallery_dl_args(
                cfg,
                config_path=dl_cfg_path,
                since=since,
                until=until,
                skip_posts=skip_posts,
                max_posts=max_posts,
                video_only=video_only,
                fast_stop=fast_stop,
                dump_json=False,
                proxy_url=proxy_url,
            )
            proc = subprocess.Popen(
                gd_cmd + dl_args,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=_build_subprocess_env(),
            )
            with _lock:
                _active_proc = proc

            out_q: queue.Queue = queue.Queue()
            t_out = threading.Thread(
                target=_reader_thread,
                args=(proc.stdout, "stdout", out_q),
                daemon=True,
            )
            t_err = threading.Thread(
                target=_reader_thread,
                args=(proc.stderr, "stderr", out_q),
                daemon=True,
            )
            t_out.start()
            t_err.start()

            eof_count = 0
            while eof_count < 2:
                try:
                    tag, raw_line = out_q.get(timeout=0.2)
                except queue.Empty:
                    if _stop_event.is_set():
                        _terminate_proc(proc)
                    continue
                if raw_line is None:
                    eof_count += 1
                    continue

                for seg in raw_line.split("\r"):
                    line = seg.strip()
                    if not line:
                        continue
                    _append_log(line)

                    if tag == "stdout" and line.startswith("# "):
                        with _lock:
                            _sync_state["skipped"] += 1
                        continue

                    dl_path = (
                        _extract_downloaded_path(line, cfg.download_dir)
                        if tag == "stdout"
                        else None
                    )
                    if dl_path:
                        norm = os.path.normcase(os.path.abspath(dl_path))
                        if norm in seen_downloaded:
                            continue
                        seen_downloaded.add(norm)
                        try:
                            _record_downloaded_media_file(dl_path, cfg)
                        except sqlite3.Error:
                            logger.exception("Failed to record media file %s", dl_path)
                        with _lock:
                            _sync_state["downloaded"] += 1
                            done_cnt = _sync_state["downloaded"]
                            exp_cnt = _sync_state["expected_files"]
                            skip_cnt = _sync_state["skipped"]
                            if not rate_limited:
                                _sync_state["message"] = (
                                    f"已下载 {done_cnt} / {exp_cnt}　跳过 {skip_cnt}"
                                )
                        if on_downloaded is not None:
                            tweet = lookup_tweet_for_path(dl_path, config=cfg) or {}
                            author = (
                                str(tweet.get("author") or "").strip()
                                or _infer_author_from_filename(dl_path)
                                or "unknown"
                            )
                            chat_title = author if author.startswith("@") else f"@{author}"
                            caption = str(tweet.get("content") or "")
                            try:
                                on_downloaded(dl_path, chat_title, caption)
                            except Exception:
                                logger.exception(
                                    "x_likes on_downloaded callback failed for %s",
                                    dl_path,
                                )
                        continue

                    err_kind = _classify_error_text(line)
                    if err_kind == "auth":
                        _notify_auth("X Cookie 已失效或未登录（401/403），请重新更新 Cookie")
                    elif err_kind == "rate_limit":
                        rate_limited = True
                        with _lock:
                            _sync_state["rate_limited"] = True
                            _sync_state["message"] = (
                                "触发 X 限速（429），gallery-dl 将自动退避或稍后重试…"
                            )
                    elif err_kind == "proxy":
                        proxy_error = True

            t_out.join(timeout=2.0)
            t_err.join(timeout=2.0)
            last_rc = proc.wait()
        finally:
            with _lock:
                _active_proc = None
            _safe_unlink(dl_cfg_path)

        with _lock:
            done_cnt = _sync_state["downloaded"]
            skip_cnt = _sync_state["skipped"]
            _sync_state["last_exit_code"] = last_rc
            if _stop_event.is_set():
                _sync_state["phase"] = "stopped"
                _sync_state["message"] = f"已手动停止。本次下载 {done_cnt} 个，跳过 {skip_cnt} 个"
            elif auth_detail:
                _sync_state["phase"] = "error"
                _sync_state["message"] = auth_detail
            elif last_rc == 0:
                _sync_state["phase"] = "done"
                base_msg = f"完成：本次下载 {done_cnt} 个，跳过 {skip_cnt} 个"
                if rate_limited:
                    base_msg += "（期间曾触发 429 限速退避）"
                _sync_state["message"] = base_msg
            else:
                _sync_state["phase"] = "error"
                if rate_limited:
                    _sync_state["message"] = (
                        f"同步结束（退出码 {last_rc}）：触发 X 限速（429），"
                        f"已下载 {done_cnt} 个，请稍后重试（已下载的会自动跳过）"
                    )
                elif proxy_error:
                    _sync_state["message"] = (
                        f"同步失败（退出码 {last_rc}）：代理连接异常，请检查代理配置"
                    )
                else:
                    _sync_state["message"] = (
                        f"同步结束（退出码 {last_rc}）：本次下载 {done_cnt} 个，跳过 {skip_cnt} 个"
                    )
        _append_log("--- 全部结束 ---")
    except Exception as exc:
        logger.exception("x_likes sync worker crashed")
        _append_log(f"[异常] {exc}")
        with _lock:
            _sync_state["phase"] = "error"
            _sync_state["message"] = f"同步异常：{exc}"
            _sync_state["failed"] += 1
    finally:
        with _lock:
            _active_proc = None
            _sync_state["running"] = False
            _sync_state["finished_at"] = _now_iso()


def start_sync(
    options: Optional[dict] = None,
    config: Optional[XLikesConfig] = None,
) -> dict:
    """Launch an asynchronous two-stage X Likes sync job."""
    global _sync_thread, _last_sync_ts
    cfg = _resolve_config(config)
    raw_opts = options if isinstance(options, dict) else {}

    since = str(raw_opts.get("since") or "").strip()
    until = str(raw_opts.get("until") or "").strip()
    try:
        if since:
            _parse_date_expr(since, "起始日期")
        if until:
            _parse_date_expr(until, "截止日期")
    except ValueError as exc:
        return {"ok": False, "started": False, "message": str(exc)}

    download_dir = str(cfg.download_dir or "").strip()
    if not download_dir:
        return {
            "ok": False,
            "started": False,
            "message": "尚未配置 X 点赞下载目录（download_dir）",
        }

    cookie_status = get_cookie_status(cfg)
    if not cookie_status["ready"]:
        msg = (
            "X Cookie 文件缺少 auth_token 或 ct0，请重新导入"
            if cookie_status["exists"]
            else "尚未配置 X Cookie（请上传 cookies.txt、填写 auth_token + ct0，或配置浏览器模式）"
        )
        return {"ok": False, "started": False, "message": msg}

    gd_info = get_gallery_dl_info()
    if not gd_info["available"]:
        return {
            "ok": False,
            "started": False,
            "message": "未检测到 gallery-dl，请先安装 gallery-dl>=1.32.0",
        }

    opts = {
        "since": since,
        "until": until,
        "skip_posts": max(0, _to_int(raw_opts.get("skip_posts"), 0)),
        "max_posts": max(0, _to_int(raw_opts.get("max_posts"), 0)),
        "video_only": (
            bool(cfg.video_only)
            if raw_opts.get("video_only") is None
            else _to_bool(raw_opts.get("video_only"), cfg.video_only)
        ),
        "fast_stop": _to_bool(raw_opts.get("fast_stop"), False),
        "scan_first": _to_bool(raw_opts.get("scan_first"), True),
    }

    with _lock:
        if _sync_state["running"]:
            return {"ok": False, "started": False, "message": "同步任务正在运行中"}
        _stop_event.clear()
        proxy_url = format_proxy_url(_proxy)
        cb_downloaded = _on_downloaded
        cb_auth_error = _on_auth_error
        _last_sync_ts = time.time()
        _sync_state.clear()
        _sync_state.update(_new_sync_state())
        _sync_state["running"] = True
        _sync_state["phase"] = "scanning" if opts["scan_first"] else "downloading"
        _sync_state["message"] = "正在启动同步任务…"
        _sync_state["started_at"] = _now_iso()
        _sync_state["options"] = dict(opts)

        thread = threading.Thread(
            target=_run_sync_worker,
            args=(cfg, opts, list(gd_info["command"]), proxy_url, cb_downloaded, cb_auth_error),
            name="x-likes-sync",
            daemon=True,
        )
        _sync_thread = thread
        thread.start()

    return {"ok": True, "started": True, "message": "X 点赞同步任务已启动"}


def stop_sync() -> dict:
    """Signal the active sync worker to stop and terminate its subprocess."""
    _stop_event.set()
    with _lock:
        proc = _active_proc
        was_running = bool(_sync_state["running"])
        if was_running:
            _sync_state["message"] = "正在停止同步任务…"
    if proc is not None:
        _terminate_proc(proc)
    return {
        "ok": True,
        "stopped": was_running,
        "message": "已发送停止信号" if was_running else "当前没有运行中的同步任务",
    }


def get_sync_status(config: Optional[XLikesConfig] = None) -> dict:
    """Return a snapshot of sync progress, logs, cookies, archive, gallery-dl, and scheduler."""
    cfg = _resolve_config(config)
    with _lock:
        snap = {
            k: (list(v) if isinstance(v, deque) else (dict(v) if isinstance(v, dict) else v))
            for k, v in _sync_state.items()
        }
        sched_running = _scheduler_running
        last_ts = _last_sync_ts

    snap["cookies"] = get_cookie_status(cfg)
    snap["archive"] = get_archive_stats(cfg)
    snap["gallery_dl"] = get_gallery_dl_info()
    snap["scheduler"] = {
        "running": sched_running,
        "enabled": bool(cfg.enable and cfg.auto_sync_enable),
        "interval_minutes": int(cfg.auto_sync_interval_minutes),
        "max_posts": int(cfg.auto_sync_max_posts),
        "last_sync_at": _iso_from_ts(last_ts),
    }
    return snap


def _scheduler_loop(poll_seconds: float) -> None:
    global _scheduler_running
    interval = max(0.05, float(poll_seconds))
    try:
        while not _scheduler_stop.wait(timeout=interval):
            cfg = get_config()
            if not (cfg.enable and cfg.auto_sync_enable):
                continue
            with _lock:
                running = bool(_sync_state["running"])
                elapsed = time.time() - _last_sync_ts
            min_gap = max(5, int(cfg.auto_sync_interval_minutes)) * 60
            if not running and elapsed >= min_gap:
                logger.info("x_likes scheduler triggering auto sync (max_posts=%s)", cfg.auto_sync_max_posts)
                start_sync(
                    {
                        "max_posts": cfg.auto_sync_max_posts,
                        "video_only": cfg.video_only,
                        "scan_first": True,
                    },
                    config=cfg,
                )
    finally:
        with _lock:
            _scheduler_running = False


def start_scheduler(poll_seconds: float = 60.0) -> None:
    """Start the background auto-sync scheduler loop (idempotent)."""
    global _scheduler_thread, _scheduler_running
    with _lock:
        if _scheduler_running:
            return
        _scheduler_stop.clear()
        _scheduler_running = True
        _scheduler_thread = threading.Thread(
            target=_scheduler_loop,
            args=(poll_seconds,),
            name="x-likes-scheduler",
            daemon=True,
        )
        _scheduler_thread.start()


def stop_scheduler() -> None:
    """Stop the background auto-sync scheduler loop."""
    global _scheduler_thread, _scheduler_running
    _scheduler_stop.set()
    with _lock:
        thread = _scheduler_thread
        _scheduler_thread = None
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=3.0)
    with _lock:
        _scheduler_running = False
