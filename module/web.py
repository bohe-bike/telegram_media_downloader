"""web ui for media download"""

import json
import logging
import os
import secrets
import threading
from typing import Callable, Optional, Tuple

from flask import (
    Flask,
    Response,
    jsonify,
    redirect,
    request,
    send_file,
    send_from_directory,
    stream_with_context,
)
from flask_login import (
    LoginManager,
    UserMixin,
    current_user,
    login_required,
    login_user,
    logout_user,
)
from werkzeug.utils import safe_join

import utils
from module import history_store, notifier, organizer, web_log
from module.app import Application
from module.download_stat import (
    DownloadState,
    get_download_result,
    get_download_state,
    get_total_download_speed,
    request_cancel_download,
    set_download_state,
)
from utils.crypto import AesBase64
from utils.format import format_byte

log = logging.getLogger("werkzeug")
log.setLevel(logging.ERROR)

_flask_app = Flask(__name__)

_flask_app.secret_key = os.environ.get("TDL_SECRET_KEY", secrets.token_hex(32))
_login_manager = LoginManager()
_login_manager.login_view = "login"
_login_manager.init_app(_flask_app)
web_login_users: dict = {}
_bound_app: Optional[Application] = None
_retry_handler: Optional[Callable[[str, int], Tuple[bool, str]]] = None
_create_task_handler: Optional[Callable[[dict], Tuple[bool, str, dict]]] = None
deAesCrypt = AesBase64(
    os.environ.get("TDL_AES_KEY", "1234123412ABCDEF"),
    os.environ.get("TDL_AES_IV", "ABCDEF1234123412"),
)


class User(UserMixin):
    """Web Login User"""

    def __init__(self):
        self.sid = "root"

    @property
    def id(self):
        """ID"""
        return self.sid


@_login_manager.user_loader
def load_user(user_id):
    """
    Load a user object from the user ID.

    Returns:
        User: The user object.
    """
    if user_id in web_login_users:
        return User()
    return None


def get_flask_app() -> Flask:
    """get flask app instance"""
    return _flask_app


def bind_app(app: Optional[Application]) -> None:
    """Bind the running Application instance for settings and task operations."""
    global _bound_app
    _bound_app = app


def register_retry_handler(
    handler: Optional[Callable[[str, int], Tuple[bool, str]]]
) -> None:
    """Register callback used by the Web UI to requeue a failed download."""
    global _retry_handler
    _retry_handler = handler


def register_create_task_handler(
    handler: Optional[Callable[[dict], Tuple[bool, str, dict]]]
) -> None:
    """Register callback used by the Web UI to dispatch new download tasks."""
    global _create_task_handler
    _create_task_handler = handler


def run_web_server(app: Application):
    """
    Runs a web server using the Flask framework.
    """

    get_flask_app().run(
        app.web_host, app.web_port, debug=app.debug_web, use_reloader=False
    )


# pylint: disable = W0603
def init_web(app: Application):
    """
    Set the value of the users variable.

    Args:
        users: The list of users to set.

    Returns:
        None.
    """
    global web_login_users
    bind_app(app)
    web_log.install_log_sink()
    history_store.configure(os.path.join(app.log_file_path, "history.db"))
    notifier.configure(app.notify_config)
    if not app.organize_config.download_root:
        app.organize_config.download_root = app.save_path
    organizer.configure(app.organize_config)
    if app.web_login_secret:
        web_login_users = {"root": app.web_login_secret}
    else:
        _flask_app.config["LOGIN_DISABLED"] = True
    if app.debug_web:
        threading.Thread(target=run_web_server, args=(app,), daemon=True).start()
    else:
        threading.Thread(
            target=get_flask_app().run, daemon=True, args=(app.web_host, app.web_port)
        ).start()


@_flask_app.route("/login", methods=["GET", "POST"])
def login():
    """
    Function to handle the login route.

    Parameters:
    - No parameters

    Returns:
    - If the request method is "POST" and the username and
      password match the ones in the web_login_users dictionary,
      it returns a JSON response with a code of "1".
    - Otherwise, it returns a JSON response with a code of "0".
    - If the request method is not "POST", it returns the rendered "login.html" template.
    """
    if request.method == "POST":
        username = "root"
        web_login_form = {}
        for key, value in request.form.items():
            if value:
                value = deAesCrypt.decrypt(value)
            web_login_form[key] = value

        if not web_login_form.get("password"):
            return jsonify({"code": "0"})

        password = web_login_form["password"]
        if username in web_login_users and web_login_users[username] == password:
            user = User()
            login_user(user)
            return jsonify({"code": "1"})

        return jsonify({"code": "0"})

    return redirect("/app/")


@_flask_app.route("/auth_status")
def auth_status():
    """返回是否需要登录 / 当前是否已登录（供 React 前端探测）。"""
    if _flask_app.config.get("LOGIN_DISABLED") or not web_login_users:
        return jsonify({"login_required": False, "authenticated": True})

    return jsonify(
        {"login_required": True, "authenticated": bool(current_user.is_authenticated)}
    )


@_flask_app.route("/logout", methods=["POST", "GET"])
def logout():
    """退出登录。"""
    logout_user()
    if request.method == "POST":
        return jsonify({"ok": True})
    return redirect("/app/")


def _app_dir() -> str:
    """React 前端构建产物目录（module/static/app）。"""
    return os.path.join(os.path.dirname(__file__), "static", "app")


@_flask_app.route("/")
def index():
    """Index：跳转到新的 React 前端。"""
    return redirect("/app/")


@_flask_app.route("/app/")
@_flask_app.route("/app/<path:path>")
def react_app(path: str = ""):
    """托管 React SPA（history 路由回退到 index.html）。

    前端自身通过 /auth_status 区分登录态；这里的静态资源不做登录拦截，
    接口层仍由 @login_required 保护。
    """
    app_dir = _app_dir()
    index_file = os.path.join(app_dir, "index.html")
    if not os.path.isfile(index_file):
        return (
            "前端尚未构建。请先运行 `cd webui && npm run build` 生成 module/static/app。",
            503,
        )
    # 静态资源存在就直接返回，否则回退到 index.html 交给前端路由
    if path:
        safe_path = safe_join(app_dir, path)
        if safe_path and os.path.isfile(safe_path):
            return send_from_directory(app_dir, path)
    return send_from_directory(app_dir, "index.html")


@_flask_app.route("/get_download_status")
@login_required
def get_download_speed():
    """Get download speed and state"""
    is_paused = get_download_state() is DownloadState.StopDownload
    return jsonify(
        download_speed=format_byte(get_total_download_speed()) + "/s",
        upload_speed="0.00 B/s",
        download_state="continue" if is_paused else "pause",
        is_paused=is_paused,
    )


@_flask_app.route("/get_download_summary")
@login_required
def get_download_summary():
    """Return compact lifecycle counters for the web dashboard."""
    summary = {
        "total": 0,
        "queued": 0,
        "retrying": 0,
        "downloading": 0,
        "success": 0,
        "failed": 0,
        "skipped": 0,
    }
    for messages in get_download_result().values():
        for value in messages.values():
            is_active = value.get(
                "is_active", value["down_byte"] != value["total_size"]
            )
            default_state = (
                "downloading"
                if is_active
                else (
                    "success" if value["down_byte"] == value["total_size"] else "failed"
                )
            )
            state = value.get("state", default_state)
            summary["total"] += 1
            summary[state if state in summary else default_state] += 1

    return jsonify(summary)


@_flask_app.route("/set_download_state", methods=["POST"])
@login_required
def web_set_download_state():
    """Set download state"""
    state = request.args.get("state")

    if state == "continue" and get_download_state() is DownloadState.StopDownload:
        set_download_state(DownloadState.Downloading)
        return "pause"

    if state == "pause" and get_download_state() is DownloadState.Downloading:
        set_download_state(DownloadState.StopDownload)
        return "continue"

    return state


@_flask_app.route("/get_app_version")
def get_app_version():
    """Get telegram_media_downloader version"""
    return utils.__version__


@_flask_app.route("/get_download_list")
@login_required
def get_download_list():
    """get download list"""
    if request.args.get("already_down") is None:
        return "[]"

    already_down = request.args.get("already_down") == "true"

    download_result = get_download_result()
    items = []
    for chat_id, messages in download_result.items():
        for idx, value in messages.items():
            is_finished = (
                value.get("is_active", value["down_byte"] != value["total_size"])
                is False
            )

            if already_down != is_finished:
                continue

            total_size = value["total_size"]
            progress = (
                round(value["down_byte"] / total_size * 100, 1) if total_size > 0 else 0
            )
            state = value.get(
                "state", "success" if is_finished and progress == 100 else "downloading"
            )
            items.append(
                {
                    "chat": str(chat_id),
                    "chat_title": value.get("chat_title") or str(chat_id),
                    "id": str(idx),
                    "filename": os.path.basename(value["file_name"]),
                    "total_size": format_byte(total_size),
                    "download_progress": str(progress),
                    "download_speed": format_byte(value["download_speed"]) + "/s",
                    "save_path": value["file_name"].replace("\\", "/"),
                    "status": state,
                    "reason": value.get("reason", ""),
                    "attempt": value.get("attempt", 1),
                    "retry_count": value.get("retry_count", 0),
                    "task_id": value.get("task_id", 0),
                    "updated_at": value.get("updated_at", value.get("end_time", 0)),
                }
            )

    def _numeric(value) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return 0

    if already_down:
        # 已结束任务按完成时间倒序，最新的结果排在最前面。
        items.sort(key=lambda item: item["updated_at"], reverse=True)
    else:
        # 活动任务使用稳定的排序键，避免每秒刷新时行序跳动。
        items.sort(
            key=lambda item: (
                item["task_id"],
                _numeric(item["chat"]),
                _numeric(item["id"]),
            )
        )
    return jsonify(items)


@_flask_app.route("/get_organize_plan")
@login_required
def get_organize_plan():
    """Return the post-download organize plan."""
    return jsonify(organizer.get_plan())


@_flask_app.route("/refresh_organize_plan", methods=["POST"])
@login_required
def refresh_organize_plan():
    """Rebuild the post-download organize plan."""
    return jsonify(organizer.build_plan())


@_flask_app.route("/execute_organize_plan", methods=["POST"])
@login_required
def execute_organize_plan():
    """Execute planned organize entries (sync by default, or async with progress)."""
    payload = request.get_json(silent=True) or {}
    entry_ids = (
        payload.get("entry_ids")
        or request.args.getlist("entry_id")
        or request.form.getlist("entry_id")
        or None
    )
    if entry_ids:
        entry_ids = [str(entry_id) for entry_id in entry_ids]

    conflict_policy = payload.get("conflict_policy")
    fallback_tag = payload.get("fallback_move_on_tag_error")
    run_async = bool(payload.get("async", False))

    if run_async:
        return jsonify(
            organizer.start_execute_plan(
                entry_ids=entry_ids,
                conflict_policy=conflict_policy,
                fallback_move_on_tag_error=fallback_tag,
            )
        )

    return jsonify(
        organizer.execute_plan(
            entry_ids=entry_ids,
            conflict_policy=conflict_policy,
            fallback_move_on_tag_error=fallback_tag,
        )
    )


@_flask_app.route("/get_organize_execute_status")
@login_required
def get_organize_execute_status():
    """Return live progress for background organize execution."""
    return jsonify(
        {
            "job": organizer.get_execute_status(),
            "plan": organizer.get_plan(rebuild=False),
        }
    )


@_flask_app.route("/update_organize_entry", methods=["POST"])
@login_required
def update_organize_entry():
    """Manually update an organize plan entry's author and optionally save rules."""
    payload = request.get_json(silent=True) or {}
    entry_id = str(payload.get("entry_id") or "").strip()
    if not entry_id:
        return jsonify({"ok": False, "message": "缺少 entry_id"}), 400
    author = str(payload.get("author") or "")
    save_alias = str(payload.get("save_alias") or "")
    save_channel_rule = bool(payload.get("save_channel_rule", False))
    return jsonify(
        organizer.update_entry_author(
            entry_id=entry_id,
            author=author,
            save_alias=save_alias,
            save_channel_rule=save_channel_rule,
        )
    )


@_flask_app.route("/preview_organize_entry/<entry_id>")
@login_required
def preview_organize_entry(entry_id: str):
    """Stream an audio/video file belonging to the current organize plan (Range supported)."""
    found = organizer.get_entry_source_path(entry_id)
    if not found:
        return jsonify({"ok": False, "message": "未找到可预览的媒体文件"}), 404
    file_path, _ = found
    return send_file(file_path, conditional=True)


@_flask_app.route("/get_organize_rules")
@login_required
def get_organize_rules():
    """Return persisted author alias and channel default rules."""
    return jsonify(organizer.get_rules())


@_flask_app.route("/save_organize_rule", methods=["POST"])
@login_required
def save_organize_rule():
    """Add or update an author alias or channel default author rule."""
    payload = request.get_json(silent=True) or {}
    rule_type = str(payload.get("rule_type") or "")
    key = str(payload.get("key") or "")
    value = str(payload.get("value") or "")
    result = organizer.upsert_rule(rule_type, key, value)
    return jsonify(result), (200 if result["ok"] else 400)


@_flask_app.route("/delete_organize_rule", methods=["POST"])
@login_required
def delete_organize_rule():
    """Delete a persisted author alias or channel default author rule."""
    payload = request.get_json(silent=True) or {}
    rule_type = str(payload.get("rule_type") or "")
    key = str(payload.get("key") or "")
    result = organizer.delete_rule(rule_type, key)
    return jsonify(result), (200 if result["ok"] else 400)


@_flask_app.route("/get_organize_backups")
@login_required
def get_organize_backups():
    """List organizer backup batches and total disk usage."""
    return jsonify(organizer.list_backups())


@_flask_app.route("/rollback_organize_backup", methods=["POST"])
@login_required
def rollback_organize_backup():
    """Restore files from a specific organizer backup batch."""
    payload = request.get_json(silent=True) or {}
    batch_id = str(payload.get("batch_id") or "").strip()
    if not batch_id:
        return jsonify({"ok": False, "message": "缺少 batch_id"}), 400
    result = organizer.rollback_backup(batch_id)
    return jsonify(result), (200 if result["ok"] else 400)


@_flask_app.route("/cleanup_organize_backups", methods=["POST"])
@login_required
def cleanup_organize_backups():
    """Remove a specific backup batch or batches older than N days."""
    payload = request.get_json(silent=True) or {}
    batch_id = str(payload.get("batch_id") or "").strip()
    older_than_days = payload.get("older_than_days")
    if older_than_days is not None:
        try:
            older_than_days = int(older_than_days)
        except (TypeError, ValueError):
            return jsonify({"ok": False, "message": "older_than_days 必须为整数"}), 400
    result = organizer.cleanup_backups(
        batch_id=batch_id,
        older_than_days=older_than_days,
    )
    return jsonify(result), (200 if result["ok"] else 400)


@_flask_app.route("/get_logs")
@login_required
def get_logs():
    """Query buffered runtime logs."""
    try:
        limit = int(request.args.get("limit", 200))
    except ValueError:
        limit = 200
    try:
        after_seq = int(request.args.get("after_seq", 0))
    except ValueError:
        after_seq = 0
    level = request.args.get("level", "")
    query = request.args.get("q", "")
    return jsonify(
        web_log.get_logs(limit=limit, level=level, query=query, after_seq=after_seq)
    )


@_flask_app.route("/stream_logs")
@login_required
def stream_logs():
    """Stream runtime logs as Server-Sent Events (SSE)."""
    try:
        cursor = int(request.args.get("after_seq", 0))
    except ValueError:
        cursor = 0

    @stream_with_context
    def _generate():
        nonlocal cursor
        initial = web_log.get_logs(limit=200, after_seq=cursor)
        for item in initial["logs"]:
            cursor = max(cursor, item["seq"])
            yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
        while True:
            new_items = web_log.wait_for_logs(cursor, timeout=15.0)
            if not new_items:
                yield ": keepalive\n\n"
                continue
            for item in new_items:
                cursor = max(cursor, item["seq"])
                yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"

    return Response(
        _generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@_flask_app.route("/clear_logs", methods=["POST"])
@login_required
def clear_logs():
    """Clear the in-memory runtime log buffer."""
    web_log.clear_logs()
    return jsonify({"ok": True})


@_flask_app.route("/cancel_download_task", methods=["POST"])
@login_required
def cancel_download_task():
    """Cancel a single active download task."""
    payload = request.get_json(silent=True) or {}
    chat = payload.get("chat")
    msg_id = payload.get("id")
    if chat is None or msg_id is None:
        return jsonify({"ok": False, "message": "缺少 chat 或 id"}), 400
    try:
        msg_id_int = int(msg_id)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "message": "无效的 id"}), 400

    cancelled = request_cancel_download(chat, msg_id_int)
    web_log.append_log(
        "WARNING",
        f"Web requested cancellation for chat={chat} message={msg_id_int}",
        "module.web:cancel_download_task",
    )
    return jsonify(
        {
            "ok": True,
            "cancelled": cancelled,
            "message": f"已取消任务 Message[{msg_id_int}]" if cancelled else "已登记取消标记",
        }
    )


@_flask_app.route("/retry_download_task", methods=["POST"])
@login_required
def retry_download_task():
    """Retry one or more failed download tasks."""
    payload = request.get_json(silent=True) or {}
    items = payload.get("items")
    if not items and payload.get("chat") is not None and payload.get("id") is not None:
        items = [{"chat": payload["chat"], "id": payload["id"]}]
    if not isinstance(items, list) or not items:
        return jsonify({"ok": False, "message": "缺少待重试的任务列表"}), 400

    succeeded = 0
    failed = 0
    messages = []
    for item in items:
        chat = item.get("chat")
        msg_id = item.get("id")
        if chat is None or msg_id is None:
            failed += 1
            continue
        try:
            msg_id_int = int(msg_id)
        except (TypeError, ValueError):
            failed += 1
            continue

        if _retry_handler is not None:
            ok, msg = _retry_handler(str(chat), msg_id_int)
        elif _bound_app is not None:
            ok = False
            msg = f"未找到频道 {chat} 的下载配置"
            for cfg_chat_id, chat_cfg in _bound_app.chat_download_config.items():
                if str(cfg_chat_id) == str(chat):
                    if msg_id_int not in chat_cfg.ids_to_retry:
                        chat_cfg.ids_to_retry.append(msg_id_int)
                    ok = True
                    msg = f"已加入待重试列表 Message[{msg_id_int}]"
                    break
        else:
            ok = False
            msg = "当前为独立预览模式，未连接下载器"

        if ok:
            succeeded += 1
        else:
            failed += 1
        messages.append(msg)

    web_log.append_log(
        "INFO",
        f"Web retry requested: total={len(items)}, queued={succeeded}, failed={failed}",
        "module.web:retry_download_task",
    )
    return jsonify(
        {
            "ok": succeeded > 0,
            "queued": succeeded,
            "failed": failed,
            "message": messages[0]
            if len(messages) == 1
            else f"已提交重试：成功 {succeeded}，未匹配 {failed}",
        }
    )


def _serialize_settings() -> dict:
    org = organizer.get_config()
    app = _bound_app
    proxy = getattr(app, "proxy", {}) if app else {}
    cloud = getattr(app, "cloud_drive_config", None) if app else None

    return {
        "version": utils.__version__,
        "can_save": bool(app is not None and getattr(app, "config_file", "")),
        "general": {
            "save_path": getattr(app, "save_path", "") if app else "",
            "max_download_task": int(getattr(app, "max_download_task", 5)) if app else 5,
            "failed_download_retry_count": int(
                getattr(app, "failed_download_retry_count", 2)
            )
            if app
            else 2,
            "failed_download_retry_interval": int(
                getattr(app, "failed_download_retry_interval", 30)
            )
            if app
            else 30,
            "download_media_timeout": int(getattr(app, "download_media_timeout", 3600))
            if app
            else 3600,
            "enable_global_dedup": bool(getattr(app, "enable_global_dedup", True))
            if app
            else True,
        },
        "proxy": {
            "enabled": bool(proxy and proxy.get("hostname")),
            "scheme": str(proxy.get("scheme", "socks5")) if isinstance(proxy, dict) else "socks5",
            "hostname": str(proxy.get("hostname", "")) if isinstance(proxy, dict) else "",
            "port": int(proxy.get("port", 0) or 0) if isinstance(proxy, dict) else 0,
        },
        "organize": {
            "enable": bool(org.enable),
            "sync_root": org.sync_root or "",
            "download_root": org.download_root or "",
            "audio_dir": org.audio_dir or "mp3",
            "video_dir": org.video_dir or "mp4",
            "pending_dir": org.pending_dir or "未整理",
            "backup_dir": org.backup_dir or ".organize_backup",
            "write_audio_tags": bool(org.write_audio_tags),
            "fallback_move_on_tag_error": bool(org.fallback_move_on_tag_error),
            "conflict_policy": org.conflict_policy or "skip",
            "remote_mount_mode": bool(org.remote_mount_mode),
            "verify_target_mode": org.verify_target_mode or "sha256",
            "mount_sentinel": org.mount_sentinel or "",
            "mount_health": organizer.check_mount_health(org),
            "auto_learn_aliases": bool(org.auto_learn_aliases),
            "scan_library_roots": bool(org.scan_library_roots),
            "scan_download_root": bool(org.scan_download_root),
            "source_markers": list(org.source_markers or []),
        },
        "cloud_drive": {
            "enable_upload_file": bool(cloud.enable_upload_file) if cloud else False,
            "upload_adapter": str(cloud.upload_adapter) if cloud else "rclone",
            "remote_dir": str(cloud.remote_dir) if cloud else "",
        },
        "notify": {
            "enable": bool(notifier.get_config().enable),
            "webhook_url": notifier.get_config().webhook_url or "",
            "bark_url": notifier.get_config().bark_url or "",
            "feishu_webhook": notifier.get_config().feishu_webhook or "",
            "telegram_chat_id": notifier.get_config().telegram_chat_id or "",
            "has_telegram_bot_token": bool(notifier.get_config().telegram_bot_token),
            "on_organize_complete": bool(notifier.get_config().on_organize_complete),
            "on_mount_blocked": bool(notifier.get_config().on_mount_blocked),
            "on_download_complete": bool(notifier.get_config().on_download_complete),
            "on_download_failed": bool(notifier.get_config().on_download_failed),
        },
    }


@_flask_app.route("/get_settings")
@login_required
def get_settings():
    """Return safe runtime settings for the Settings HUD page."""
    return jsonify(_serialize_settings())


@_flask_app.route("/save_settings", methods=["POST"])
@login_required
def save_settings():
    """Update organize and download runtime settings and persist to config.yaml."""
    payload = request.get_json(silent=True) or {}
    org = organizer.get_config()
    app = _bound_app

    org_in = payload.get("organize")
    if isinstance(org_in, dict):
        if "enable" in org_in:
            org.enable = bool(org_in["enable"])
        if "sync_root" in org_in:
            org.sync_root = str(org_in["sync_root"] or "").strip()
        if "download_root" in org_in:
            org.download_root = str(org_in["download_root"] or "").strip()
        if org_in.get("audio_dir"):
            org.audio_dir = str(org_in["audio_dir"]).strip()
        if org_in.get("video_dir"):
            org.video_dir = str(org_in["video_dir"]).strip()
        if org_in.get("pending_dir"):
            org.pending_dir = str(org_in["pending_dir"]).strip()
        if org_in.get("backup_dir"):
            org.backup_dir = str(org_in["backup_dir"]).strip()
        if "write_audio_tags" in org_in:
            org.write_audio_tags = bool(org_in["write_audio_tags"])
        if "fallback_move_on_tag_error" in org_in:
            org.fallback_move_on_tag_error = bool(org_in["fallback_move_on_tag_error"])
        if "conflict_policy" in org_in:
            policy = str(org_in["conflict_policy"] or "").strip().lower()
            if policy in organizer.VALID_CONFLICT_POLICIES:
                org.conflict_policy = policy
        if "remote_mount_mode" in org_in:
            org.remote_mount_mode = bool(org_in["remote_mount_mode"])
        if "verify_target_mode" in org_in:
            vmode = str(org_in["verify_target_mode"] or "").strip().lower()
            if vmode in organizer.VALID_VERIFY_MODES:
                org.verify_target_mode = vmode
        if "mount_sentinel" in org_in:
            org.mount_sentinel = str(org_in["mount_sentinel"] or "").strip()
        if "auto_learn_aliases" in org_in:
            org.auto_learn_aliases = bool(org_in["auto_learn_aliases"])
        if "scan_library_roots" in org_in:
            org.scan_library_roots = bool(org_in["scan_library_roots"])
        if "scan_download_root" in org_in:
            org.scan_download_root = bool(org_in["scan_download_root"])
        if isinstance(org_in.get("source_markers"), list):
            org.source_markers = [
                str(m).strip() for m in org_in["source_markers"] if str(m).strip()
            ]
        organizer.configure(org)

    gen_in = payload.get("general")
    if app is not None and isinstance(gen_in, dict):
        if "max_download_task" in gen_in:
            try:
                app.max_download_task = max(1, min(int(gen_in["max_download_task"]), 64))
            except (TypeError, ValueError):
                pass
        if "failed_download_retry_count" in gen_in:
            try:
                app.failed_download_retry_count = max(
                    0, min(int(gen_in["failed_download_retry_count"]), 20)
                )
            except (TypeError, ValueError):
                pass
        if "failed_download_retry_interval" in gen_in:
            try:
                app.failed_download_retry_interval = max(
                    1, min(int(gen_in["failed_download_retry_interval"]), 3600)
                )
            except (TypeError, ValueError):
                pass
        if "download_media_timeout" in gen_in:
            try:
                app.download_media_timeout = max(
                    0, min(int(gen_in["download_media_timeout"]), 86400)
                )
            except (TypeError, ValueError):
                pass
        if "enable_global_dedup" in gen_in:
            app.enable_global_dedup = bool(gen_in["enable_global_dedup"])

    notify_in = payload.get("notify")
    ncfg = notifier.get_config()
    if isinstance(notify_in, dict):
        if "enable" in notify_in:
            ncfg.enable = bool(notify_in["enable"])
        for field in ("webhook_url", "bark_url", "feishu_webhook", "telegram_chat_id"):
            if field in notify_in:
                setattr(ncfg, field, str(notify_in[field] or "").strip())
        if notify_in.get("telegram_bot_token"):
            ncfg.telegram_bot_token = str(notify_in["telegram_bot_token"]).strip()
        elif notify_in.get("clear_telegram_bot_token"):
            ncfg.telegram_bot_token = ""
        for flag in (
            "on_organize_complete",
            "on_mount_blocked",
            "on_download_complete",
            "on_download_failed",
        ):
            if flag in notify_in:
                setattr(ncfg, flag, bool(notify_in[flag]))
        notifier.configure(ncfg)
        if app is not None:
            app.notify_config = ncfg

    persisted = False
    if app is not None:
        if isinstance(app.config, dict):
            app.config["max_download_task"] = app.max_download_task
            app.config["failed_download_retry_count"] = app.failed_download_retry_count
            app.config["failed_download_retry_interval"] = app.failed_download_retry_interval
            app.config["download_media_timeout"] = app.download_media_timeout
            app.config["enable_global_dedup"] = app.enable_global_dedup
            org_cfg = app.config.get("organize")
            if not isinstance(org_cfg, dict):
                org_cfg = {}
                app.config["organize"] = org_cfg
            org_cfg["enable"] = org.enable
            org_cfg["sync_root"] = org.sync_root
            org_cfg["download_root"] = org.download_root
            org_cfg["audio_dir"] = org.audio_dir
            org_cfg["video_dir"] = org.video_dir
            org_cfg["pending_dir"] = org.pending_dir
            org_cfg["backup_dir"] = org.backup_dir
            org_cfg["write_audio_tags"] = org.write_audio_tags
            org_cfg["fallback_move_on_tag_error"] = org.fallback_move_on_tag_error
            org_cfg["conflict_policy"] = org.conflict_policy
            org_cfg["remote_mount_mode"] = org.remote_mount_mode
            org_cfg["verify_target_mode"] = org.verify_target_mode
            org_cfg["mount_sentinel"] = org.mount_sentinel
            org_cfg["auto_learn_aliases"] = org.auto_learn_aliases
            org_cfg["scan_library_roots"] = org.scan_library_roots
            org_cfg["scan_download_root"] = org.scan_download_root
            org_cfg["source_markers"] = list(org.source_markers)
            app.config["notify"] = {
                "enable": ncfg.enable,
                "webhook_url": ncfg.webhook_url,
                "bark_url": ncfg.bark_url,
                "feishu_webhook": ncfg.feishu_webhook,
                "telegram_bot_token": ncfg.telegram_bot_token,
                "telegram_chat_id": ncfg.telegram_chat_id,
                "on_organize_complete": ncfg.on_organize_complete,
                "on_mount_blocked": ncfg.on_mount_blocked,
                "on_download_complete": ncfg.on_download_complete,
                "on_download_failed": ncfg.on_download_failed,
            }
        if getattr(app, "config_file", "") and os.path.isfile(app.config_file):
            try:
                app.update_config(False)
                persisted = True
            except Exception as exc:
                web_log.append_log(
                    "ERROR",
                    f"Failed to persist config.yaml: {exc}",
                    "module.web:save_settings",
                )
                return (
                    jsonify(
                        {
                            "ok": False,
                            "message": f"内存已更新，但写入配置文件失败: {exc}",
                            "settings": _serialize_settings(),
                        }
                    ),
                    500,
                )

    web_log.append_log(
        "INFO",
        f"Settings updated via Web UI (persisted={persisted})",
        "module.web:save_settings",
    )
    return jsonify(
        {
            "ok": True,
            "persisted": persisted,
            "message": "设置已保存并写入 config.yaml（整理配置已即时生效）"
            if persisted
            else "设置已在当前会话生效",
            "settings": _serialize_settings(),
        }
    )


@_flask_app.route("/get_analytics")
@login_required
def get_analytics():
    """Return SQLite-backed cumulative metrics, N-day trend, and top channels."""
    try:
        days = int(request.args.get("days", 7))
    except ValueError:
        days = 7
    return jsonify(history_store.get_analytics(days=days))


@_flask_app.route("/get_history")
@login_required
def get_history():
    """Query persistent download or organize history from SQLite."""
    history_type = (request.args.get("type") or "download").strip().lower()
    status = request.args.get("status", "")
    chat = request.args.get("chat", "")
    query = request.args.get("q", "")
    try:
        limit = int(request.args.get("limit", 100))
    except ValueError:
        limit = 100
    try:
        offset = int(request.args.get("offset", 0))
    except ValueError:
        offset = 0

    if history_type == "organize":
        return jsonify(
            history_store.query_organize_history(
                limit=limit, offset=offset, status=status, query=query
            )
        )
    return jsonify(
        history_store.query_download_history(
            limit=limit, offset=offset, status=status, chat=chat, query=query
        )
    )


@_flask_app.route("/get_fingerprints")
@login_required
def get_fingerprints():
    """List global deduplication fingerprints."""
    query = request.args.get("q", "")
    try:
        limit = int(request.args.get("limit", 100))
    except ValueError:
        limit = 100
    return jsonify(history_store.list_fingerprints(query=query, limit=limit))


@_flask_app.route("/delete_fingerprint", methods=["POST"])
@login_required
def delete_fingerprint():
    """Remove a deduplication fingerprint so the media can be downloaded again."""
    payload = request.get_json(silent=True) or {}
    uid = str(payload.get("file_unique_id") or "").strip()
    result = history_store.delete_fingerprint(uid)
    return jsonify(result), (200 if result["ok"] else 400)


@_flask_app.route("/create_download_task", methods=["POST"])
@login_required
def create_download_task():
    """Dispatch a new download task (links or channel range) from the Web UI."""
    payload = request.get_json(silent=True) or {}
    mode = str(payload.get("mode") or "links").strip().lower()
    if mode not in ("links", "range"):
        return jsonify({"ok": False, "message": "无效的任务模式（仅支持 links / range）"}), 400

    if _create_task_handler is None:
        return (
            jsonify(
                {
                    "ok": False,
                    "message": "当前为本地预览模式，未连接 Telegram 客户端；运行 python media_downloader.py 后即可直接下发任务",
                }
            ),
            503,
        )

    ok, msg, meta = _create_task_handler(payload)
    web_log.append_log(
        "INFO" if ok else "WARNING",
        f"Web create_download_task ({mode}): {msg}",
        "module.web:create_download_task",
    )
    return jsonify({"ok": ok, "message": msg, "meta": meta}), (200 if ok else 400)


@_flask_app.route("/test_notification", methods=["POST"])
@login_required
def test_notification():
    """Send a test notification to all configured notification channels."""
    payload = request.get_json(silent=True) or {}
    cfg = notifier.get_config()
    if isinstance(payload.get("notify"), dict):
        # Allow testing unsaved form values before clicking Save.
        temp = notifier.NotifyConfig()
        temp.webhook_url = cfg.webhook_url
        temp.bark_url = cfg.bark_url
        temp.feishu_webhook = cfg.feishu_webhook
        temp.telegram_bot_token = cfg.telegram_bot_token
        temp.telegram_chat_id = cfg.telegram_chat_id
        n_in = payload["notify"]
        for field in ("webhook_url", "bark_url", "feishu_webhook", "telegram_chat_id"):
            if field in n_in:
                setattr(temp, field, str(n_in[field] or "").strip())
        if n_in.get("telegram_bot_token"):
            temp.telegram_bot_token = str(n_in["telegram_bot_token"]).strip()
        cfg = temp

    result = notifier.send_notification(
        "Media Fetch 测试通知",
        "如果你收到了这条消息，说明 Telegram Media Downloader 通知推送渠道已配置成功。",
        event="test",
        level="info",
        force=True,
        config=cfg,
    )
    return jsonify(result), (200 if result["ok"] else 400)
