"""Lightweight bridge to a self-hosted MeTube (yt-dlp Web UI) instance."""
import ipaddress
import json
import logging
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import List, Optional

from module import web_log

logger = logging.getLogger(__name__)

VALID_QUALITIES = {"best", "2160", "1440", "1080", "720", "480", "audio"}
VALID_FORMATS = {"any", "mp4", "mp3", "m4a", "opus", "wav", "flac"}
_URL_RE = re.compile(r"https?://[^\s<>\"'\]）】]+", re.I)
_TELEGRAM_HOSTS = {"t.me", "telegram.me", "telegram.dog"}
_KNOWN_VIDEO_HOST_RE = re.compile(
    r"(?:^|\.)(?:youtube\.com|youtu\.be|music\.youtube\.com|bilibili\.com|b23\.tv|twitter\.com|x\.com|tiktok\.com|twitch\.tv|vimeo\.com|nicovideo\.jp)$",
    re.I,
)


def normalize_base_url(url: str) -> str:
    """Normalize a MeTube base URL, auto-prepending ``http://`` for bare ``host:port``."""
    clean = str(url or "").strip().rstrip("/")
    if not clean:
        return ""
    if not re.match(r"^https?://", clean, re.I):
        clean = f"http://{clean}"
    return clean


def extract_external_urls(text: str) -> List[str]:
    """Extract non-Telegram HTTP(S) URLs from a message body (preserving order)."""
    if not text:
        return []
    urls: List[str] = []
    seen = set()
    for match in _URL_RE.finditer(text):
        raw = match.group(0).rstrip(".,;:!?)）]】。，；：！？")
        try:
            host = (urllib.parse.urlparse(raw).hostname or "").strip().lower()
        except Exception:
            continue
        if not host or host in _TELEGRAM_HOSTS or host.endswith(".t.me"):
            continue
        if raw not in seen:
            seen.add(raw)
            urls.append(raw)
    return urls


def is_known_video_url(url: str) -> bool:
    """Return True if ``url`` belongs to a common video/audio platform (YouTube, B站, X, etc.)."""
    try:
        host = (urllib.parse.urlparse(url).hostname or "").strip().lower()
    except Exception:
        return False
    return bool(host and _KNOWN_VIDEO_HOST_RE.search(host))


class MeTubeConfig:
    """Configuration for dispatching external video/audio URLs to MeTube."""

    def __init__(self):
        self.enable: bool = False
        self.url: str = ""
        self.default_quality: str = "best"
        self.default_format: str = "any"
        self.default_folder: str = ""


def assign_metube_config(config: MeTubeConfig, raw: dict) -> MeTubeConfig:
    """Apply a raw ``metube`` config section to ``config``."""
    if not isinstance(raw, dict):
        return config
    if "enable" in raw:
        config.enable = bool(raw["enable"])
    if raw.get("url") is not None:
        config.url = normalize_base_url(str(raw["url"]))
    if raw.get("default_quality") is not None:
        q = str(raw["default_quality"]).strip().lower()
        if q in VALID_QUALITIES:
            config.default_quality = q
    if raw.get("default_format") is not None:
        fmt = str(raw["default_format"]).strip().lower()
        if fmt in VALID_FORMATS:
            config.default_format = fmt
    if raw.get("default_folder") is not None:
        config.default_folder = str(raw["default_folder"]).strip()
    return config


_lock = threading.RLock()
_config = MeTubeConfig()


def configure(config: Optional[MeTubeConfig]) -> None:
    global _config
    with _lock:
        _config = config or MeTubeConfig()


def get_config() -> MeTubeConfig:
    with _lock:
        return _config


def _is_local_host(url: str) -> bool:
    """Return True if ``url`` points to loopback, private LAN, .local, or Docker service name."""
    try:
        host = (urllib.parse.urlparse(url).hostname or "").strip().lower()
    except Exception:
        return False
    if not host:
        return False
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        return True
    if "." not in host and ":" not in host:
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local
    except ValueError:
        return False


_REAL_URLOPEN = urllib.request.urlopen


def _open_url(req: urllib.request.Request, timeout: float = 12.0):
    """Open URL while bypassing global HTTP(S) proxy for LAN / Docker-internal targets."""
    has_proxy_env = any(
        os.environ.get(k)
        for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY")
    )
    if (
        urllib.request.urlopen is _REAL_URLOPEN
        and has_proxy_env
        and _is_local_host(req.full_url)
    ):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _post_add(base_url: str, payload: dict, timeout: float = 12.0) -> dict:
    endpoint = f"{base_url.rstrip('/')}/add"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=data,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
        },
        method="POST",
    )
    with _open_url(req, timeout=timeout) as resp:
        if resp.status >= 400:
            raise RuntimeError(f"HTTP {resp.status}")
        raw = resp.read().decode("utf-8", errors="replace").strip()
        if not raw:
            return {"status": "ok"}
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {"status": "ok"}
        if isinstance(parsed, dict) and parsed.get("status") == "error":
            raise RuntimeError(str(parsed.get("msg") or "MeTube returned error"))
        return parsed if isinstance(parsed, dict) else {"status": "ok"}


def check_connection(config: Optional[MeTubeConfig] = None, timeout: float = 8.0) -> dict:
    """Verify connectivity to the configured MeTube server."""
    cfg = config or get_config()
    base_url = normalize_base_url(cfg.url)
    if not base_url:
        return {"ok": False, "message": "尚未配置 MeTube 服务地址"}
    endpoint = f"{base_url}/history"
    req = urllib.request.Request(endpoint, headers={"Accept": "application/json"}, method="GET")
    try:
        with _open_url(req, timeout=timeout) as resp:
            if resp.status >= 400:
                msg = f"MeTube 返回异常状态 HTTP {resp.status}"
                web_log.append_log("WARNING", f"MeTube connection check failed ({base_url}): {msg}", "module.metube:check_connection")
                return {"ok": False, "message": msg}
            raw = resp.read().decode("utf-8", errors="replace").strip()
            queue_len = 0
            if raw:
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict) and isinstance(parsed.get("queue"), list):
                        queue_len = len(parsed["queue"])
                except ValueError:
                    pass
        return {
            "ok": True,
            "message": f"MeTube 连接正常（{base_url}，当前下载队列 {queue_len} 项）",
            "queue": queue_len,
        }
    except Exception as exc:
        msg = f"无法连接 MeTube ({base_url}): {exc}"
        web_log.append_log("WARNING", msg, "module.metube:check_connection")
        return {"ok": False, "message": msg}


def add_downloads(
    urls: List[str],
    *,
    quality: str = "",
    fmt: str = "",
    folder: Optional[str] = None,
    config: Optional[MeTubeConfig] = None,
) -> dict:
    """Queue one or more YouTube/external URLs in MeTube via ``POST /add``."""
    cfg = config or get_config()
    if not cfg.enable:
        return {
            "ok": False,
            "queued": 0,
            "errors": [],
            "message": "MeTube 联动未启用，请先在「系统设置」中启用并填写 MeTube 地址",
        }
    base_url = normalize_base_url(cfg.url)
    if not base_url:
        return {
            "ok": False,
            "queued": 0,
            "errors": [],
            "message": "尚未配置 MeTube 服务地址（例如 http://metube:8081）",
        }

    clean_urls = [str(u).strip() for u in (urls or []) if str(u).strip()]
    if not clean_urls:
        return {
            "ok": False,
            "queued": 0,
            "errors": [],
            "message": "请至少粘贴一条视频/音频链接",
        }

    chosen_fmt = (fmt or cfg.default_format or "any").strip().lower()
    if chosen_fmt not in VALID_FORMATS:
        chosen_fmt = "any"
    chosen_quality = (quality or cfg.default_quality or "best").strip().lower()
    if chosen_quality not in VALID_QUALITIES:
        chosen_quality = "best"
    if chosen_fmt in {"mp3", "m4a", "opus", "wav", "flac"}:
        chosen_quality = "best"
    chosen_folder = (folder if folder else cfg.default_folder or "").strip()

    queued = 0
    errors: List[str] = []
    for url in clean_urls:
        payload = {
            "url": url,
            "quality": chosen_quality,
            "format": chosen_fmt,
        }
        if chosen_folder:
            payload["folder"] = chosen_folder
        try:
            _post_add(base_url, payload)
            queued += 1
        except Exception as exc:
            errors.append(f"{url}: {exc}")
            logger.warning("MeTube add failed for %s: %s", url, exc)

    if queued > 0:
        web_log.append_log(
            "INFO",
            f"Dispatched {queued}/{len(clean_urls)} URL(s) to MeTube ({chosen_fmt}/{chosen_quality})",
            "module.metube:add_downloads",
        )
    if errors:
        web_log.append_log(
            "WARNING",
            f"MeTube dispatch errors: {'; '.join(errors[:3])}",
            "module.metube:add_downloads",
        )

    return {
        "ok": queued > 0 and not errors,
        "queued": queued,
        "errors": errors,
        "message": (
            f"已推送 {queued} 条链接到 MeTube 下载队列（完成后将由整理引擎自动扫描）"
            if not errors
            else (
                f"已推送 {queued} 条，失败 {len(errors)} 条（{errors[0]}）"
                if queued
                else f"推送 MeTube 失败：{errors[0]}"
            )
        ),
    }
