"""Media server library refresh dispatcher (Emby, Jellyfin, Navidrome/Subsonic)."""
import hashlib
import ipaddress
import json
import logging
import os
import secrets
import threading
import urllib.parse
import urllib.request
from typing import Callable, List, Optional, Tuple

from module import web_log

logger = logging.getLogger(__name__)


class MediaServerConfig:
    """Configuration for post-organize media server library refreshes."""

    def __init__(self):
        self.enable: bool = False
        self.refresh_after_organize: bool = True
        self.emby_url: str = ""
        self.emby_api_key: str = ""
        self.jellyfin_url: str = ""
        self.jellyfin_api_key: str = ""
        self.navidrome_url: str = ""
        self.navidrome_username: str = ""
        self.navidrome_password: str = ""


def assign_media_server_config(
    config: MediaServerConfig, raw: dict
) -> MediaServerConfig:
    """Apply a raw ``media_server`` config section to ``config``."""
    if not isinstance(raw, dict):
        return config
    if "enable" in raw:
        config.enable = bool(raw["enable"])
    if "refresh_after_organize" in raw:
        config.refresh_after_organize = bool(raw["refresh_after_organize"])
    for field in (
        "emby_url",
        "emby_api_key",
        "jellyfin_url",
        "jellyfin_api_key",
        "navidrome_url",
        "navidrome_username",
        "navidrome_password",
    ):
        if raw.get(field) is not None:
            setattr(config, field, str(raw[field]).strip())
    return config


_lock = threading.RLock()
_config = MediaServerConfig()


def configure(config: Optional[MediaServerConfig]) -> None:
    """Set the active media server configuration."""
    global _config
    with _lock:
        _config = config or MediaServerConfig()


def get_config() -> MediaServerConfig:
    """Return the active media server configuration."""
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


def _open_url(req: urllib.request.Request, timeout: float = 10.0):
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


def _refresh_emby_like(base_url: str, api_key: str, timeout: float = 10.0) -> None:
    endpoint = f"{base_url.rstrip('/')}/Library/Refresh"
    req = urllib.request.Request(
        endpoint,
        data=b"",
        headers={
            "X-Emby-Token": api_key,
            "Accept": "application/json",
        },
        method="POST",
    )
    with _open_url(req, timeout=timeout) as resp:
        if resp.status >= 400:
            raise RuntimeError(f"HTTP {resp.status}")


def _refresh_navidrome(
    base_url: str, username: str, password: str, timeout: float = 10.0
) -> None:
    salt = secrets.token_hex(6)
    token = hashlib.md5(f"{password}{salt}".encode("utf-8")).hexdigest()
    query = urllib.parse.urlencode(
        {
            "u": username,
            "t": token,
            "s": salt,
            "v": "1.16.1",
            "c": "MediaFetch",
            "f": "json",
        }
    )
    endpoint = f"{base_url.rstrip('/')}/rest/startScan?{query}"
    req = urllib.request.Request(
        endpoint,
        headers={"Accept": "application/json"},
        method="GET",
    )
    with _open_url(req, timeout=timeout) as resp:
        if resp.status >= 400:
            raise RuntimeError(f"HTTP {resp.status}")
        raw_body = resp.read().decode("utf-8", errors="replace").strip()
        if raw_body:
            try:
                parsed = json.loads(raw_body)
            except ValueError as exc:
                raise RuntimeError(f"非 JSON 响应: {exc}") from exc
            subsonic = parsed.get("subsonic-response")
            if isinstance(subsonic, dict) and subsonic.get("status") != "ok":
                err = subsonic.get("error") or {}
                detail = err.get("message") or subsonic.get("status") or "unknown error"
                raise RuntimeError(str(detail))


def trigger_refresh(
    *,
    force: bool = False,
    config: Optional[MediaServerConfig] = None,
) -> dict:
    """Trigger library scans on all configured media servers synchronously."""
    cfg = config or get_config()
    if not force:
        if not cfg.enable:
            return {
                "ok": False,
                "triggered": 0,
                "targets": [],
                "errors": [],
                "message": "媒体服务器刷新未启用",
            }
        if not cfg.refresh_after_organize:
            return {
                "ok": False,
                "triggered": 0,
                "targets": [],
                "errors": [],
                "message": "整理完成后自动刷新未启用",
            }

    targets: List[Tuple[str, Callable[[], None]]] = []
    if cfg.emby_url and cfg.emby_api_key:
        targets.append(("Emby", lambda: _refresh_emby_like(cfg.emby_url, cfg.emby_api_key)))
    if cfg.jellyfin_url and cfg.jellyfin_api_key:
        targets.append(
            ("Jellyfin", lambda: _refresh_emby_like(cfg.jellyfin_url, cfg.jellyfin_api_key))
        )
    if cfg.navidrome_url and cfg.navidrome_username and cfg.navidrome_password:
        targets.append(
            (
                "Navidrome",
                lambda: _refresh_navidrome(
                    cfg.navidrome_url, cfg.navidrome_username, cfg.navidrome_password
                ),
            )
        )

    if not targets:
        return {
            "ok": False,
            "triggered": 0,
            "targets": [],
            "errors": [],
            "message": "尚未配置任何媒体服务器（Emby / Jellyfin / Navidrome）",
        }

    triggered: List[str] = []
    errors: List[str] = []
    for name, fn in targets:
        try:
            fn()
            triggered.append(name)
        except Exception as exc:
            err_msg = f"{name}: {exc}"
            errors.append(err_msg)
            logger.warning("Media server refresh via %s failed: %s", name, exc)

    if triggered:
        web_log.append_log(
            "INFO",
            f"Media server refresh triggered: {', '.join(triggered)}",
            "module.media_server:trigger_refresh",
        )
    if errors:
        web_log.append_log(
            "WARNING",
            f"Media server refresh errors: {'; '.join(errors)}",
            "module.media_server:trigger_refresh",
        )

    return {
        "ok": len(triggered) > 0 and not errors,
        "triggered": len(triggered),
        "targets": triggered,
        "errors": errors,
        "message": (
            f"已触发媒体库刷新：{'、'.join(triggered)}"
            if not errors
            else (
                f"已触发 {'、'.join(triggered)}，失败 {len(errors)} 个（{'; '.join(errors)}）"
                if triggered
                else f"媒体库刷新失败：{'; '.join(errors)}"
            )
        ),
    }


def trigger_refresh_async(config: Optional[MediaServerConfig] = None) -> None:
    """Fire-and-forget media server library refresh in a background daemon thread."""
    cfg = config or get_config()
    if not cfg.enable or not cfg.refresh_after_organize:
        return
    threading.Thread(
        target=trigger_refresh,
        kwargs={"force": False, "config": cfg},
        daemon=True,
    ).start()
