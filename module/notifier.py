"""Lightweight notification dispatcher (Webhook, Bark, Feishu, Telegram Bot)."""
import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, List, Optional

from module import web_log

logger = logging.getLogger(__name__)

ALERT_COOLDOWN_SECONDS = 600


class NotifyConfig:
    """Notification channel and event trigger configuration."""

    def __init__(self):
        self.enable: bool = False
        self.webhook_url: str = ""
        self.bark_url: str = ""
        self.feishu_webhook: str = ""
        self.telegram_bot_token: str = ""
        self.telegram_chat_id: str = ""
        self.on_organize_complete: bool = True
        self.on_mount_blocked: bool = True
        self.on_download_complete: bool = True
        self.on_download_failed: bool = False
        self.on_disk_low: bool = True


def assign_notify_config(config: NotifyConfig, raw: dict) -> NotifyConfig:
    """Apply a raw ``notify`` config section to ``config``."""
    if not isinstance(raw, dict):
        return config
    config.enable = bool(raw.get("enable", config.enable))
    for field in (
        "webhook_url",
        "bark_url",
        "feishu_webhook",
        "telegram_bot_token",
        "telegram_chat_id",
    ):
        if raw.get(field) is not None:
            setattr(config, field, str(raw[field]).strip())
    for flag in (
        "on_organize_complete",
        "on_mount_blocked",
        "on_download_complete",
        "on_download_failed",
        "on_disk_low",
    ):
        if flag in raw:
            setattr(config, flag, bool(raw[flag]))
    return config


_lock = threading.RLock()
_config = NotifyConfig()
_last_sent_by_key: Dict[str, float] = {}


def configure(config: Optional[NotifyConfig]) -> None:
    global _config
    with _lock:
        _config = config or NotifyConfig()


def get_config() -> NotifyConfig:
    with _lock:
        return _config


def reset_cooldowns() -> None:
    with _lock:
        _last_sent_by_key.clear()


def _post_json(url: str, payload: dict, timeout: float = 8.0) -> None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status >= 400:
            raise RuntimeError(f"HTTP {resp.status}")


def _send_bark(bark_url: str, title: str, body: str) -> None:
    base = bark_url.rstrip("/")
    _post_json(base, {"title": title, "body": body, "group": "MediaFetch"})


def _send_feishu(webhook_url: str, title: str, body: str) -> None:
    _post_json(
        webhook_url,
        {
            "msg_type": "text",
            "content": {"text": f"[{title}]\n{body}"},
        },
    )


def _send_telegram(bot_token: str, chat_id: str, title: str, body: str) -> None:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    _post_json(
        url,
        {
            "chat_id": chat_id,
            "text": f"[{title}]\n{body}",
        },
    )


def _send_generic_webhook(
    webhook_url: str, title: str, body: str, event: str, level: str
) -> None:
    _post_json(
        webhook_url,
        {
            "source": "telegram_media_downloader",
            "event": event,
            "level": level,
            "title": title,
            "body": body,
            "timestamp": time.time(),
        },
    )


def _event_enabled(cfg: NotifyConfig, event: str) -> bool:
    mapping = {
        "organize_complete": cfg.on_organize_complete,
        "mount_blocked": cfg.on_mount_blocked,
        "download_complete": cfg.on_download_complete,
        "download_failed": cfg.on_download_failed,
        "disk_low": cfg.on_disk_low,
    }
    return mapping.get(event, True)


def send_notification(
    title: str,
    body: str,
    *,
    event: str = "info",
    level: str = "info",
    force: bool = False,
    cooldown_key: str = "",
    config: Optional[NotifyConfig] = None,
) -> dict:
    """Dispatch notification synchronously across all configured channels."""
    cfg = config or get_config()
    if not force:
        if not cfg.enable:
            return {"ok": False, "sent": 0, "errors": [], "message": "通知未启用"}
        if not _event_enabled(cfg, event):
            return {"ok": False, "sent": 0, "errors": [], "message": f"事件 {event} 未启用"}
        if cooldown_key:
            now = time.time()
            with _lock:
                last = _last_sent_by_key.get(cooldown_key, 0.0)
                if now - last < ALERT_COOLDOWN_SECONDS:
                    return {
                        "ok": False,
                        "sent": 0,
                        "errors": [],
                        "message": "冷却期内已抑制重复告警",
                    }
                _last_sent_by_key[cooldown_key] = now

    channels: List[tuple] = []
    if cfg.webhook_url:
        channels.append(
            ("webhook", lambda: _send_generic_webhook(cfg.webhook_url, title, body, event, level))
        )
    if cfg.bark_url:
        channels.append(("bark", lambda: _send_bark(cfg.bark_url, title, body)))
    if cfg.feishu_webhook:
        channels.append(("feishu", lambda: _send_feishu(cfg.feishu_webhook, title, body)))
    if cfg.telegram_bot_token and cfg.telegram_chat_id:
        channels.append(
            (
                "telegram",
                lambda: _send_telegram(cfg.telegram_bot_token, cfg.telegram_chat_id, title, body),
            )
        )

    if not channels:
        return {
            "ok": False,
            "sent": 0,
            "errors": [],
            "message": "尚未配置任何通知渠道（Webhook / Bark / 飞书 / Telegram）",
        }

    sent = 0
    errors: List[str] = []
    for name, fn in channels:
        try:
            fn()
            sent += 1
        except Exception as exc:
            err_msg = f"{name}: {exc}"
            errors.append(err_msg)
            logger.warning("Notification via %s failed: %s", name, exc)

    if sent > 0:
        web_log.append_log(
            "INFO",
            f"Notification sent ({sent}/{len(channels)}): [{title}] {body[:120]}",
            "module.notifier:send_notification",
        )
    return {
        "ok": sent > 0 and not errors,
        "sent": sent,
        "errors": errors,
        "message": (
            f"通知已发送到 {sent} 个渠道"
            if not errors
            else f"已发送 {sent} 个渠道，失败 {len(errors)} 个（{'; '.join(errors)}）"
        ),
    }


def send_notification_async(
    title: str,
    body: str,
    *,
    event: str = "info",
    level: str = "info",
    cooldown_key: str = "",
    config: Optional[NotifyConfig] = None,
) -> None:
    """Fire-and-forget notification in a background daemon thread."""
    cfg = config or get_config()
    if not cfg.enable or not _event_enabled(cfg, event):
        return
    threading.Thread(
        target=send_notification,
        kwargs={
            "title": title,
            "body": body,
            "event": event,
            "level": level,
            "cooldown_key": cooldown_key,
            "config": cfg,
        },
        daemon=True,
    ).start()
