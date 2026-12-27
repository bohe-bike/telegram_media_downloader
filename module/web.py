"""web ui for media download"""

import json
import logging
import os
import secrets
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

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
from module import (
    archive,
    disk_guard,
    history_store,
    media_server,
    metube,
    notifier,
    organizer,
    tg_auth,
    web_log,
    x_likes,
)
from module.peach import service as peach_service
from module.peach.config import assign_peach_config, peach_config_to_dict
from module.peach.routes import peach_bp
from module.app import Application, ChatDownloadConfig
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
_flask_app.config["SESSION_COOKIE_HTTPONLY"] = True
_flask_app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
if peach_bp is not None and "peach" not in _flask_app.blueprints:
    _flask_app.register_blueprint(peach_bp)
_login_manager = LoginManager()
_login_manager.login_view = "login"
_login_manager.init_app(_flask_app)
web_login_users: dict = {}
_login_rate_lock = threading.Lock()
_login_failures: Dict[str, List[float]] = {}
_LOGIN_MAX_ATTEMPTS = 10
_LOGIN_WINDOW_SECONDS = 300.0
_bound_app: Optional[Application] = None
_retry_handler: Optional[Callable[[str, int], Tuple[bool, str]]] = None
_create_task_handler: Optional[Callable[[dict], Tuple[bool, str, dict]]] = None
_sync_all_handler: Optional[Callable[[], Tuple[bool, str, dict]]] = None
_auto_sync_status_provider: Optional[Callable[[], dict]] = None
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


def register_sync_all_handler(
    handler: Optional[Callable[[], Tuple[bool, str, dict]]]
) -> None:
    """Register callback used by the Web UI to trigger an all-channel sync."""
    global _sync_all_handler
    _sync_all_handler = handler


def register_auto_sync_status_provider(
    provider: Optional[Callable[[], dict]]
) -> None:
    """Register callback returning live auto-sync scheduler status."""
    global _auto_sync_status_provider
    _auto_sync_status_provider = provider


def run_web_server(app: Application):
    """
    Runs a web server using the Flask framework.
    """

    get_flask_app().run(
        app.web_host, app.web_port, debug=app.debug_web, use_reloader=False
    )


# pylint: disable = W0603
def _wire_peach_and_x_likes(app: Application, *, start_background: bool = True) -> None:
    """Bind Peach service & X Likes downloader callbacks, proxy, and schedulers."""
    peach_cfg = getattr(app, "peach_config", None)
    x_cfg = getattr(app, "x_likes_config", None)

    if x_cfg is not None:
        def _on_x_downloaded(file_path: str, chat_title: str, caption: str) -> None:
            if organizer.get_config().enable:
                organizer.enqueue_downloaded_file(
                    file_path, chat_title, caption=caption
                )

        def _on_x_auth_error(detail: str) -> None:
            notifier.send_notification_async(
                "X 登录 Cookie 已失效",
                detail,
                event="download_failed",
                level="warning",
                cooldown_key="x_likes_auth",
            )

        x_likes.configure(
            x_cfg,
            proxy=getattr(app, "proxy", None) or None,
            on_downloaded=_on_x_downloaded,
            on_auth_error=_on_x_auth_error,
        )
        if start_background and x_cfg.enable:
            x_likes.start_scheduler()
        elif not x_cfg.enable:
            x_likes.stop_scheduler()

    if peach_cfg is not None:
        svc = peach_service.get_service()
        def _extra_undo_roots() -> List[str]:
            org_cfg = organizer.get_config()
            xl = x_likes.get_config()
            roots: List[str] = []
            if org_cfg.download_root:
                roots.append(org_cfg.download_root)
            if app is not None and getattr(app, "save_path", ""):
                roots.append(app.save_path)
            roots.extend(org_cfg.extra_scan_dirs or [])
            if xl.download_dir:
                roots.append(xl.download_dir)
            return roots

        svc.register_extra_source_roots_provider(_extra_undo_roots)
        svc.configure(peach_cfg)
        svc.register_nfo_metadata_provider(lambda p: x_likes.lookup_nfo_metadata(p))
        svc.register_notify_callback(
            lambda msg: notifier.send_notification_async(
                "Peach 媒体库通知",
                msg,
                event="organize_complete",
                level="info",
            )
        )
        if start_background and peach_cfg.enable:
            try:
                svc.startup()
                svc.start_scheduler()
            except Exception as exc:
                web_log.append_log(
                    "WARNING",
                    f"Peach service startup skipped/failed: {exc}",
                    "module.web:_wire_peach_and_x_likes",
                )
        elif not peach_cfg.enable:
            svc.stop_scheduler()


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
    media_server.configure(app.media_server_config)
    metube.configure(app.metube_config)
    disk_guard.configure(app.disk_guard_config, lambda: app.save_path)
    disk_guard.start_monitor()
    archive.configure(app.archive_config)
    if not app.organize_config.download_root:
        app.organize_config.download_root = app.save_path
    organizer.configure(app.organize_config)
    organizer.start_scheduler()
    _wire_peach_and_x_likes(app, start_background=True)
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


def _reset_login_rate_limit() -> None:
    """Clear login rate-limit buckets (used by tests)."""
    with _login_rate_lock:
        _login_failures.clear()


def _is_login_rate_limited(remote_ip: str) -> bool:
    now = time.time()
    cutoff = now - _LOGIN_WINDOW_SECONDS
    with _login_rate_lock:
        timestamps = [ts for ts in _login_failures.get(remote_ip, []) if ts >= cutoff]
        if timestamps:
            _login_failures[remote_ip] = timestamps
        else:
            _login_failures.pop(remote_ip, None)
        return len(timestamps) >= _LOGIN_MAX_ATTEMPTS


def _record_login_failure(remote_ip: str) -> None:
    now = time.time()
    cutoff = now - _LOGIN_WINDOW_SECONDS
    with _login_rate_lock:
        timestamps = [ts for ts in _login_failures.get(remote_ip, []) if ts >= cutoff]
        timestamps.append(now)
        _login_failures[remote_ip] = timestamps


def _clear_login_failures(remote_ip: str) -> None:
    with _login_rate_lock:
        _login_failures.pop(remote_ip, None)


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
    - If the request method is not "POST", it redirects to the React SPA at "/app/".
    """
    if request.method == "POST":
        remote_ip = (request.remote_addr or "unknown").strip()
        if _is_login_rate_limited(remote_ip):
            return (
                jsonify({"code": "0", "message": "登录尝试过于频繁，请稍后再试"}),
                429,
            )

        username = "root"
        web_login_form = {}
        try:
            for key, value in request.form.items():
                if value:
                    value = deAesCrypt.decrypt(value)
                web_login_form[key] = value
        except Exception:
            _record_login_failure(remote_ip)
            return jsonify({"code": "0"})

        if not web_login_form.get("password"):
            _record_login_failure(remote_ip)
            return jsonify({"code": "0"})

        password = web_login_form["password"]
        if username in web_login_users and web_login_users[username] == password:
            _clear_login_failures(remote_ip)
            user = User()
            login_user(user)
            return jsonify({"code": "1"})

        _record_login_failure(remote_ip)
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
    """Get download speed, state, and local disk watermark telemetry."""
    is_paused = get_download_state() is DownloadState.StopDownload
    return jsonify(
        download_speed=format_byte(get_total_download_speed()) + "/s",
        upload_speed="0.00 B/s",
        download_state="continue" if is_paused else "pause",
        is_paused=is_paused,
        disk=disk_guard.get_disk_status(),
        tg_auth=tg_auth.get_summary(),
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


@_flask_app.route("/get_nav_counts")
@login_required
def get_nav_counts():
    """Return lightweight sidebar badge counters without serializing full lists."""
    results_count = 0
    for messages in get_download_result().values():
        for value in messages.values():
            is_finished = (
                value.get("is_active", value["down_byte"] != value["total_size"])
                is False
            )
            if is_finished:
                results_count += 1

    plan = organizer.get_plan(rebuild=False)
    org_summary = plan.get("summary") or {}
    organize_count = (
        int(org_summary.get("move") or 0)
        + int(org_summary.get("conflict") or 0)
        + int(org_summary.get("pending") or 0)
    )

    channels_count = 0
    app = _bound_app
    if app is not None and isinstance(app.chat_download_config, dict):
        lock = getattr(app, "_config_lock", None)
        if lock is not None:
            with lock:
                channels_count = len(app.chat_download_config)
        else:
            channels_count = len(app.chat_download_config)

    return jsonify(
        {
            "results": results_count,
            "organize": organize_count,
            "channels": channels_count,
        }
    )


@_flask_app.route("/set_download_state", methods=["POST"])
@login_required
def web_set_download_state():
    """Set download state"""
    state = request.args.get("state")

    if state == "continue" and get_download_state() is DownloadState.StopDownload:
        disk_guard.clear_guard_pause()
        set_download_state(DownloadState.Downloading)
        return "pause"

    if state == "pause" and get_download_state() is DownloadState.Downloading:
        disk_guard.clear_guard_pause()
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


def parse_organize_entry_ids(payload, args_ids=None, form_ids=None):
    """解析并校验 Web 执行整理计划的 entry_ids，拒绝缺失或空选择以防误触发全量执行。"""
    if isinstance(payload, dict) and "entry_ids" in payload:
        raw = payload.get("entry_ids")
        if raw is None:
            raise ValueError("请先勾选要执行的整理项")
        if not isinstance(raw, list):
            raise ValueError("entry_ids 参数格式无效，应为数组")
        cleaned = [str(item).strip() for item in raw if str(item).strip()]
    else:
        fallback = list(args_ids or []) or list(form_ids or [])
        cleaned = [str(item).strip() for item in fallback if str(item).strip()]
    if not cleaned:
        raise ValueError("请先勾选要执行的整理项")
    return list(dict.fromkeys(cleaned))


@_flask_app.route("/execute_organize_plan", methods=["POST"])
@login_required
def execute_organize_plan():
    """Execute planned organize entries (sync by default, or async with progress)."""
    payload = request.get_json(silent=True) or {}
    try:
        entry_ids = parse_organize_entry_ids(
            payload,
            args_ids=request.args.getlist("entry_id"),
            form_ids=request.form.getlist("entry_id"),
        )
    except ValueError as exc:
        msg = str(exc)
        return jsonify({"ok": False, "started": False, "error": msg, "message": msg}), 400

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


@_flask_app.route("/update_organize_entry_category", methods=["POST"])
@login_required
def update_organize_entry_category():
    """Manually override a planned peach_vault entry's Peach category before archiving."""
    payload = request.get_json(silent=True) or {}
    entry_id = str(payload.get("entry_id") or "").strip()
    category = str(payload.get("category") or "").strip()
    if not entry_id or not category:
        return jsonify({"ok": False, "message": "缺少 entry_id 或 category"}), 400
    updater = getattr(organizer, "update_entry_peach_category", None)
    if updater is None:
        return jsonify({"ok": False, "message": "当前整理引擎不支持手动修改 Peach 分类"}), 400
    result = updater(entry_id=entry_id, category=category)
    return jsonify(result), (200 if result.get("ok") else 400)


@_flask_app.route("/bulk_update_organize_entries", methods=["POST"])
@login_required
def bulk_update_organize_entries():
    """Batch-assign an author to multiple planned entries and optionally persist a regex rule."""
    payload = request.get_json(silent=True) or {}
    entry_ids = payload.get("entry_ids")
    if not isinstance(entry_ids, list) or not entry_ids:
        return jsonify({"ok": False, "message": "请提供非空的 entry_ids 列表"}), 400
    author = str(payload.get("author") or "")
    save_pattern = str(payload.get("save_pattern") or "")
    save_channel_rule = bool(payload.get("save_channel_rule", False))
    result = organizer.bulk_update_entries_author(
        entry_ids=[str(eid) for eid in entry_ids if str(eid).strip()],
        author=author,
        save_pattern=save_pattern,
        save_channel_rule=save_channel_rule,
    )
    return jsonify(result), (200 if result["ok"] else 400)


@_flask_app.route("/preview_organize_entry/<entry_id>")
@login_required
def preview_organize_entry(entry_id: str):
    """Stream an audio/video file belonging to the current organize plan (Range supported)."""
    found = organizer.get_entry_source_path(entry_id)
    if not found:
        return jsonify({"ok": False, "message": "未找到可预览的媒体文件"}), 404
    file_path, _ = found
    return send_file(file_path, conditional=True)


@_flask_app.route("/thumbnail_organize_entry/<entry_id>")
@login_required
def thumbnail_organize_entry(entry_id: str):
    """Return a cached audio cover or video keyframe thumbnail (slot 0..2)."""
    try:
        slot = max(0, min(int(request.args.get("slot", 0)), 2))
    except ValueError:
        slot = 0
    thumb = organizer.get_entry_thumbnail(entry_id, slot=slot)
    if not thumb:
        return jsonify({"ok": False, "message": "无可用缩略图或封面"}), 404
    img_bytes, mime = thumb
    return Response(
        img_bytes,
        mimetype=mime,
        headers={"Cache-Control": "private, max-age=86400"},
    )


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


@_flask_app.route("/save_organize_profiles", methods=["POST"])
@login_required
def save_organize_profiles():
    """Save reusable audio/video media_rules and per-channel routing profiles."""
    payload = request.get_json(silent=True) or {}
    org = organizer.get_config()

    if "media_rules" in payload:
        if not isinstance(payload["media_rules"], list):
            return jsonify({"ok": False, "message": "media_rules 必须为列表"}), 400
        new_rules = []
        seen_rule_ids = set()
        for item in payload["media_rules"]:
            norm = organizer.normalize_media_rule(item)
            if not norm:
                return jsonify({"ok": False, "message": "存在无效的音视频规则配置（缺少 kind）"}), 400
            if norm["id"] in seen_rule_ids:
                return jsonify({"ok": False, "message": f"规则 ID 重复：{norm['id']}"}), 400
            seen_rule_ids.add(norm["id"])
            new_rules.append(norm)
        rule_conflicts = organizer.find_media_rule_channel_conflicts(new_rules)
        if rule_conflicts:
            first = rule_conflicts[0]
            kind_label = "音频" if first["kind"] == "audio" else "视频"
            return (
                jsonify(
                    {
                        "ok": False,
                        "message": (
                            f"频道「{first['channel']}」同时配置在多条{kind_label}规则中"
                            f"（{first['rule_a_name']} / {first['rule_b_name']}），"
                            f"同类型规则不可重复绑定同一频道"
                        ),
                    }
                ),
                400,
            )
    else:
        new_rules = list(org.media_rules or [])

    rules_by_id = {r["id"]: r for r in new_rules}

    if "channel_profiles" in payload:
        if not isinstance(payload["channel_profiles"], list):
            return jsonify({"ok": False, "message": "channel_profiles 必须为列表"}), 400
        new_profiles = []
        seen_profile_ids = set()
        for item in payload["channel_profiles"]:
            norm = organizer.normalize_channel_profile(item)
            if not norm:
                return jsonify({"ok": False, "message": "存在无效的频道整理方案"}), 400
            if norm["id"] in seen_profile_ids:
                return jsonify({"ok": False, "message": f"方案 ID 重复：{norm['id']}"}), 400
            if norm["audio_rule"]:
                ref = rules_by_id.get(norm["audio_rule"])
                if not ref or ref.get("kind") != "audio":
                    return (
                        jsonify(
                            {
                                "ok": False,
                                "message": f"方案「{norm['name']}」引用了不存在或类型不匹配的音频规则：{norm['audio_rule']}",
                            }
                        ),
                        400,
                    )
            if norm["video_rule"]:
                ref = rules_by_id.get(norm["video_rule"])
                if not ref or ref.get("kind") != "video":
                    return (
                        jsonify(
                            {
                                "ok": False,
                                "message": f"方案「{norm['name']}」引用了不存在或类型不匹配的视频规则：{norm['video_rule']}",
                            }
                        ),
                        400,
                    )
            seen_profile_ids.add(norm["id"])
            new_profiles.append(norm)
    else:
        new_profiles = list(org.channel_profiles or [])

    org.media_rules = new_rules
    org.channel_profiles = new_profiles
    organizer.configure(org)

    persisted = False
    app = _bound_app
    if app is not None and isinstance(app.config, dict):
        org_cfg = app.config.get("organize")
        if not isinstance(org_cfg, dict):
            org_cfg = {}
            app.config["organize"] = org_cfg
        org_cfg["media_rules"] = list(org.media_rules)
        org_cfg["channel_profiles"] = list(org.channel_profiles)
        if getattr(app, "config_file", "") and os.path.isfile(app.config_file):
            try:
                persisted = app.persist_config()
            except Exception as exc:
                web_log.append_log(
                    "ERROR",
                    f"Failed to persist organize profiles to config.yaml: {exc}",
                    "module.web:save_organize_profiles",
                )
                return (
                    jsonify(
                        {
                            "ok": False,
                            "message": f"内存已更新，但写入配置文件失败: {exc}",
                            "rules": organizer.get_rules(org),
                            "plan": organizer.build_plan(org),
                        }
                    ),
                    500,
                )

    plan = organizer.build_plan(org)
    web_log.append_log(
        "INFO",
        f"Organize profiles saved: rules={len(new_rules)}, profiles={len(new_profiles)}, persisted={persisted}",
        "module.web:save_organize_profiles",
    )
    suffix = "并已写入 config.yaml" if persisted else "（当前会话生效）"
    return jsonify(
        {
            "ok": True,
            "persisted": persisted,
            "message": f"已保存 {len(new_rules)} 条音视频规则、{len(new_profiles)} 个频道方案{suffix}，计划已刷新",
            "rules": organizer.get_rules(org),
            "plan": plan,
        }
    )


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


def _get_auto_sync_status() -> dict:
    if _auto_sync_status_provider is not None:
        try:
            return _auto_sync_status_provider()
        except Exception:
            pass
    app = _bound_app
    return {
        "enabled": bool(getattr(app, "auto_sync_enable", False)) if app else False,
        "interval_minutes": int(getattr(app, "auto_sync_interval_minutes", 60)) if app else 60,
        "running": False,
        "last_run_at": 0.0,
        "next_run_at": 0.0,
        "last_queued": 0,
        "last_channels": 0,
        "last_message": "",
    }


def _serialize_settings() -> dict:
    org = organizer.get_config()
    dg = disk_guard.get_config()
    arc = archive.get_config()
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
            "auto_sync_enable": bool(getattr(app, "auto_sync_enable", False))
            if app
            else False,
            "auto_sync_interval_minutes": int(
                getattr(app, "auto_sync_interval_minutes", 60)
            )
            if app
            else 60,
            "auto_sync_status": _get_auto_sync_status(),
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
            "extra_scan_dirs": list(org.extra_scan_dirs or []),
            "cleanup_sidecar_info_json": bool(org.cleanup_sidecar_info_json),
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
            "auto_organize_enable": bool(org.auto_organize_enable),
            "auto_organize_interval_minutes": int(org.auto_organize_interval_minutes),
            "auto_organize_min_confidence": float(org.auto_organize_min_confidence),
            "auto_organize_existing_only": bool(org.auto_organize_existing_only),
            "auto_backup_cleanup_enable": bool(org.auto_backup_cleanup_enable),
            "auto_backup_retention_days": int(org.auto_backup_retention_days),
            "media_rules": list(org.media_rules or []),
            "channel_profiles": list(org.channel_profiles or []),
            "scheduler_status": organizer.get_scheduler_status(),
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
            "on_disk_low": bool(notifier.get_config().on_disk_low),
        },
        "media_server": {
            "enable": bool(media_server.get_config().enable),
            "refresh_after_organize": bool(
                media_server.get_config().refresh_after_organize
            ),
            "emby_url": media_server.get_config().emby_url or "",
            "has_emby_api_key": bool(media_server.get_config().emby_api_key),
            "jellyfin_url": media_server.get_config().jellyfin_url or "",
            "has_jellyfin_api_key": bool(media_server.get_config().jellyfin_api_key),
            "navidrome_url": media_server.get_config().navidrome_url or "",
            "navidrome_username": media_server.get_config().navidrome_username or "",
            "has_navidrome_password": bool(
                media_server.get_config().navidrome_password
            ),
        },
        "metube": {
            "enable": bool(metube.get_config().enable),
            "url": metube.get_config().url or "",
            "default_quality": metube.get_config().default_quality or "best",
            "default_format": metube.get_config().default_format or "any",
            "default_folder": metube.get_config().default_folder or "",
        },
        "disk_guard": {
            "enable": bool(dg.enable),
            "min_free_gb": float(dg.min_free_gb),
            "resume_free_gb": float(dg.resume_free_gb),
            "check_interval_seconds": int(dg.check_interval_seconds),
            "auto_pause": bool(dg.auto_pause),
            "auto_resume": bool(dg.auto_resume),
            "status": disk_guard.get_disk_status(
                path=getattr(app, "save_path", None) if app else None,
                config=dg,
            ),
        },
        "archive": {
            "enable": bool(arc.enable),
            "passwords": list(arc.passwords or []),
            "delete_after_extract": bool(arc.delete_after_extract),
            "enqueue_to_organizer": bool(arc.enqueue_to_organizer),
            "max_extract_size_mb": int(arc.max_extract_size_mb),
            "seven_z_available": archive.is_7z_available(),
        },
        "peach": peach_config_to_dict(
            getattr(app, "peach_config", None) or peach_service.get_service().config
        ),
        "x_likes": x_likes.x_likes_config_to_dict(
            getattr(app, "x_likes_config", None) or x_likes.get_config()
        ),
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
        if isinstance(org_in.get("extra_scan_dirs"), list):
            org.extra_scan_dirs = [
                str(d).strip() for d in org_in["extra_scan_dirs"] if str(d).strip()
            ]
        if "cleanup_sidecar_info_json" in org_in:
            org.cleanup_sidecar_info_json = bool(org_in["cleanup_sidecar_info_json"])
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
        if "auto_organize_enable" in org_in:
            org.auto_organize_enable = bool(org_in["auto_organize_enable"])
        if "auto_organize_interval_minutes" in org_in:
            try:
                org.auto_organize_interval_minutes = max(
                    5, min(int(org_in["auto_organize_interval_minutes"]), 1440)
                )
            except (TypeError, ValueError):
                pass
        if "auto_organize_min_confidence" in org_in:
            try:
                org.auto_organize_min_confidence = round(
                    max(0.5, min(float(org_in["auto_organize_min_confidence"]), 1.0)), 2
                )
            except (TypeError, ValueError):
                pass
        if "auto_organize_existing_only" in org_in:
            org.auto_organize_existing_only = bool(
                org_in["auto_organize_existing_only"]
            )
        if "auto_backup_cleanup_enable" in org_in:
            org.auto_backup_cleanup_enable = bool(org_in["auto_backup_cleanup_enable"])
        if "auto_backup_retention_days" in org_in:
            try:
                org.auto_backup_retention_days = max(
                    1, min(int(org_in["auto_backup_retention_days"]), 365)
                )
            except (TypeError, ValueError):
                pass
        if isinstance(org_in.get("media_rules"), list):
            parsed_rules = []
            seen_rule_ids = set()
            for item in org_in["media_rules"]:
                norm = organizer.normalize_media_rule(item)
                if norm and norm["id"] not in seen_rule_ids:
                    seen_rule_ids.add(norm["id"])
                    parsed_rules.append(norm)
            org.media_rules = parsed_rules
        if isinstance(org_in.get("channel_profiles"), list):
            parsed_profiles = []
            seen_profile_ids = set()
            for item in org_in["channel_profiles"]:
                norm = organizer.normalize_channel_profile(item)
                if norm and norm["id"] not in seen_profile_ids:
                    seen_profile_ids.add(norm["id"])
                    parsed_profiles.append(norm)
            org.channel_profiles = parsed_profiles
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
        if "auto_sync_enable" in gen_in:
            app.auto_sync_enable = bool(gen_in["auto_sync_enable"])
        if "auto_sync_interval_minutes" in gen_in:
            try:
                app.auto_sync_interval_minutes = max(
                    5, min(int(gen_in["auto_sync_interval_minutes"]), 1440)
                )
            except (TypeError, ValueError):
                pass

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
            "on_disk_low",
        ):
            if flag in notify_in:
                setattr(ncfg, flag, bool(notify_in[flag]))
        notifier.configure(ncfg)
        if app is not None:
            app.notify_config = ncfg

    ms_in = payload.get("media_server")
    mscfg = media_server.get_config()
    if isinstance(ms_in, dict):
        if "enable" in ms_in:
            mscfg.enable = bool(ms_in["enable"])
        if "refresh_after_organize" in ms_in:
            mscfg.refresh_after_organize = bool(ms_in["refresh_after_organize"])
        for field in ("emby_url", "jellyfin_url", "navidrome_url", "navidrome_username"):
            if field in ms_in:
                setattr(mscfg, field, str(ms_in[field] or "").strip())
        for secret_field, clear_flag in (
            ("emby_api_key", "clear_emby_api_key"),
            ("jellyfin_api_key", "clear_jellyfin_api_key"),
            ("navidrome_password", "clear_navidrome_password"),
        ):
            if ms_in.get(secret_field):
                setattr(mscfg, secret_field, str(ms_in[secret_field]).strip())
            elif ms_in.get(clear_flag):
                setattr(mscfg, secret_field, "")
        media_server.configure(mscfg)
        if app is not None:
            app.media_server_config = mscfg

    mt_in = payload.get("metube")
    mtcfg = metube.get_config()
    if isinstance(mt_in, dict):
        metube.assign_metube_config(mtcfg, mt_in)
        metube.configure(mtcfg)
        if app is not None:
            app.metube_config = mtcfg

    dg_in = payload.get("disk_guard")
    dgcfg = disk_guard.get_config()
    if isinstance(dg_in, dict):
        disk_guard.assign_disk_guard_config(dgcfg, dg_in)
        disk_guard.configure(dgcfg)
        if app is not None:
            app.disk_guard_config = dgcfg
        if dgcfg.enable:
            disk_guard.check_once(
                path=getattr(app, "save_path", None) if app else None,
                config=dgcfg,
            )

    arc_in = payload.get("archive")
    arccfg = archive.get_config()
    if isinstance(arc_in, dict):
        archive.assign_archive_config(arccfg, arc_in)
        archive.configure(arccfg)
        if app is not None:
            app.archive_config = arccfg

    peach_in = payload.get("peach")
    if isinstance(peach_in, dict):
        import copy

        base_peach_cfg = (
            app.peach_config
            if app is not None and getattr(app, "peach_config", None) is not None
            else peach_service.get_service().config
        )
        candidate_peach_cfg = copy.deepcopy(base_peach_cfg)
        assign_peach_config(candidate_peach_cfg, peach_in, apply_env=False)
        svc = peach_service.get_service()
        try:
            svc.configure(candidate_peach_cfg)
        except RuntimeError as exc:
            return (
                jsonify(
                    {
                        "ok": False,
                        "message": str(exc),
                        "settings": _serialize_settings(),
                    }
                ),
                409,
            )
        if app is not None:
            app.peach_config = candidate_peach_cfg
        if candidate_peach_cfg.enable:
            try:
                # 热更新绝不能调用 startup()，避免将运行中的任务标记为 interrupted
                svc.ensure_initialized()
                svc.start_scheduler()
            except Exception as exc:
                web_log.append_log(
                    "WARNING",
                    f"Peach service reconfigure warning: {exc}",
                    "module.web:save_settings",
                )
        else:
            svc.stop_scheduler()

    xl_in = payload.get("x_likes")
    if isinstance(xl_in, dict):
        xl_cfg = (
            app.x_likes_config
            if app is not None and getattr(app, "x_likes_config", None) is not None
            else x_likes.get_config()
        )
        x_likes.assign_x_likes_config(xl_cfg, xl_in)
        if app is not None:
            app.x_likes_config = xl_cfg
            _wire_peach_and_x_likes(app, start_background=False)
            if xl_cfg.enable:
                x_likes.start_scheduler()
            else:
                x_likes.stop_scheduler()
        else:
            x_likes.configure(xl_cfg)

    persisted = False
    if app is not None:
        if isinstance(app.config, dict):
            app.config["max_download_task"] = app.max_download_task
            app.config["failed_download_retry_count"] = app.failed_download_retry_count
            app.config["failed_download_retry_interval"] = app.failed_download_retry_interval
            app.config["download_media_timeout"] = app.download_media_timeout
            app.config["enable_global_dedup"] = app.enable_global_dedup
            app.config["auto_sync_enable"] = app.auto_sync_enable
            app.config["auto_sync_interval_minutes"] = app.auto_sync_interval_minutes
            org_cfg = app.config.get("organize")
            if not isinstance(org_cfg, dict):
                org_cfg = {}
                app.config["organize"] = org_cfg
            org_cfg["enable"] = org.enable
            org_cfg["sync_root"] = org.sync_root
            org_cfg["download_root"] = org.download_root
            org_cfg["extra_scan_dirs"] = list(org.extra_scan_dirs)
            org_cfg["cleanup_sidecar_info_json"] = org.cleanup_sidecar_info_json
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
            org_cfg["auto_organize_enable"] = org.auto_organize_enable
            org_cfg["auto_organize_interval_minutes"] = org.auto_organize_interval_minutes
            org_cfg["auto_organize_min_confidence"] = org.auto_organize_min_confidence
            org_cfg["auto_organize_existing_only"] = org.auto_organize_existing_only
            org_cfg["auto_backup_cleanup_enable"] = org.auto_backup_cleanup_enable
            org_cfg["auto_backup_retention_days"] = org.auto_backup_retention_days
            if org.media_rules or "media_rules" in org_cfg:
                org_cfg["media_rules"] = list(org.media_rules or [])
            if org.channel_profiles or "channel_profiles" in org_cfg:
                org_cfg["channel_profiles"] = list(org.channel_profiles or [])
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
                "on_disk_low": ncfg.on_disk_low,
            }
            app.config["media_server"] = {
                "enable": mscfg.enable,
                "refresh_after_organize": mscfg.refresh_after_organize,
                "emby_url": mscfg.emby_url,
                "emby_api_key": mscfg.emby_api_key,
                "jellyfin_url": mscfg.jellyfin_url,
                "jellyfin_api_key": mscfg.jellyfin_api_key,
                "navidrome_url": mscfg.navidrome_url,
                "navidrome_username": mscfg.navidrome_username,
                "navidrome_password": mscfg.navidrome_password,
            }
            app.config["metube"] = {
                "enable": mtcfg.enable,
                "url": mtcfg.url,
                "default_quality": mtcfg.default_quality,
                "default_format": mtcfg.default_format,
                "default_folder": mtcfg.default_folder,
            }
            app.config["disk_guard"] = {
                "enable": dgcfg.enable,
                "min_free_gb": dgcfg.min_free_gb,
                "resume_free_gb": dgcfg.resume_free_gb,
                "check_interval_seconds": dgcfg.check_interval_seconds,
                "auto_pause": dgcfg.auto_pause,
                "auto_resume": dgcfg.auto_resume,
            }
            app.config["archive"] = {
                "enable": arccfg.enable,
                "passwords": list(arccfg.passwords),
                "delete_after_extract": arccfg.delete_after_extract,
                "enqueue_to_organizer": arccfg.enqueue_to_organizer,
                "max_extract_size_mb": arccfg.max_extract_size_mb,
            }
            if getattr(app, "peach_config", None) is not None:
                app.config["peach"] = peach_config_to_dict(app.peach_config)
            if getattr(app, "x_likes_config", None) is not None:
                app.config["x_likes"] = x_likes.x_likes_config_to_dict(
                    app.x_likes_config
                )
        if getattr(app, "config_file", "") and os.path.isfile(app.config_file):
            try:
                persisted = app.persist_config()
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

    # Smart fallback: if user pastes YouTube / external video URLs in "01 LINKS",
    # automatically dispatch them to MeTube instead of rejecting as invalid t.me links.
    if mode == "links":
        raw_links = payload.get("links")
        if isinstance(raw_links, str):
            link_items = [line.strip() for line in raw_links.splitlines() if line.strip()]
        elif isinstance(raw_links, list):
            link_items = [str(x).strip() for x in raw_links if str(x).strip()]
        else:
            link_items = []
        ext_urls: list = []
        tg_links: list = []
        for item in link_items:
            found_ext = metube.extract_external_urls(item)
            if found_ext and "t.me/" not in item.lower() and "telegram.me/" not in item.lower():
                ext_urls.extend(found_ext)
            else:
                tg_links.append(item)
        if ext_urls and not tg_links:
            result = metube.add_downloads(ext_urls)
            return jsonify({"ok": result["ok"], "message": result["message"], "meta": result}), (
                200 if result["ok"] else 400
            )
        if ext_urls and tg_links and metube.get_config().enable:
            mt_res = metube.add_downloads(ext_urls)
            payload = dict(payload)
            payload["links"] = tg_links
            if _create_task_handler is not None:
                ok, msg, meta = _create_task_handler(payload)
                combined_msg = f"{msg}；{mt_res['message']}"
                return jsonify({"ok": ok or mt_res["ok"], "message": combined_msg, "meta": meta}), (
                    200 if (ok or mt_res["ok"]) else 400
                )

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


@_flask_app.route("/test_media_server", methods=["POST"])
@login_required
def test_media_server():
    """Trigger a manual library refresh (or test unsaved media server settings)."""
    payload = request.get_json(silent=True) or {}
    cfg = media_server.get_config()
    if isinstance(payload.get("media_server"), dict):
        temp = media_server.MediaServerConfig()
        temp.emby_url = cfg.emby_url
        temp.emby_api_key = cfg.emby_api_key
        temp.jellyfin_url = cfg.jellyfin_url
        temp.jellyfin_api_key = cfg.jellyfin_api_key
        temp.navidrome_url = cfg.navidrome_url
        temp.navidrome_username = cfg.navidrome_username
        temp.navidrome_password = cfg.navidrome_password
        ms_in = payload["media_server"]
        for field in ("emby_url", "jellyfin_url", "navidrome_url", "navidrome_username"):
            if field in ms_in:
                setattr(temp, field, str(ms_in[field] or "").strip())
        for secret_field in ("emby_api_key", "jellyfin_api_key", "navidrome_password"):
            if ms_in.get(secret_field):
                setattr(temp, secret_field, str(ms_in[secret_field]).strip())
        cfg = temp

    result = media_server.trigger_refresh(force=True, config=cfg)
    return jsonify(result), (200 if result["ok"] else 400)


@_flask_app.route("/test_metube", methods=["POST"])
@login_required
def test_metube():
    """Verify connectivity to the configured (or unsaved) MeTube server."""
    payload = request.get_json(silent=True) or {}
    cfg = metube.get_config()
    if isinstance(payload.get("metube"), dict):
        temp = metube.MeTubeConfig()
        temp.url = cfg.url
        metube.assign_metube_config(temp, payload["metube"])
        cfg = temp
    result = metube.check_connection(config=cfg)
    return jsonify(result), (200 if result["ok"] else 400)


@_flask_app.route("/metube_add", methods=["POST"])
@login_required
def metube_add():
    """Dispatch one or more YouTube/external URLs to MeTube for yt-dlp downloading."""
    payload = request.get_json(silent=True) or {}
    raw_urls = payload.get("urls")
    if isinstance(raw_urls, str):
        urls = [line.strip() for line in raw_urls.splitlines() if line.strip()]
    elif isinstance(raw_urls, list):
        urls = [str(u).strip() for u in raw_urls if str(u).strip()]
    elif payload.get("url"):
        urls = [str(payload["url"]).strip()]
    else:
        urls = []

    result = metube.add_downloads(
        urls,
        quality=str(payload.get("quality") or ""),
        fmt=str(payload.get("format") or ""),
        folder=payload.get("folder") if "folder" in payload else None,
    )
    return jsonify(result), (200 if result["ok"] else 400)


@_flask_app.route("/tg_auth_status", methods=["GET"])
@login_required
def tg_auth_status():
    """Return current Telegram account session / web re-login state."""
    return jsonify(tg_auth.get_status())


@_flask_app.route("/tg_auth_send_code", methods=["POST"])
@login_required
def tg_auth_send_code():
    """Start web-based Telegram login by requesting a verification code."""
    payload = request.get_json(silent=True) or {}
    phone_number = str(payload.get("phone_number") or "").strip()
    result = tg_auth.send_code(phone_number)
    return jsonify(result), (200 if result.get("ok") else 400)


@_flask_app.route("/tg_auth_sign_in", methods=["POST"])
@login_required
def tg_auth_sign_in():
    """Submit Telegram verification code for the pending web login."""
    payload = request.get_json(silent=True) or {}
    code = str(payload.get("code") or "").strip()
    result = tg_auth.sign_in(code)
    status_code = 200 if (result.get("ok") or result.get("need_password")) else 400
    return jsonify(result), status_code


@_flask_app.route("/tg_auth_password", methods=["POST"])
@login_required
def tg_auth_password():
    """Submit Telegram 2FA cloud password for the pending web login."""
    payload = request.get_json(silent=True) or {}
    password = str(payload.get("password") or "")
    result = tg_auth.submit_password(password)
    return jsonify(result), (200 if result.get("ok") else 400)


@_flask_app.route("/tg_auth_cancel", methods=["POST"])
@login_required
def tg_auth_cancel():
    """Cancel any pending web-based Telegram login flow."""
    result = tg_auth.cancel()
    return jsonify(result), (200 if result.get("ok") else 400)


@_flask_app.route("/run_auto_organize_now", methods=["POST"])
@login_required
def run_auto_organize_now():
    """Run one cycle of conservative high-confidence auto-organizing immediately."""
    payload = request.get_json(silent=True) or {}
    include_cleanup = bool(payload.get("include_cleanup", False))
    result = organizer.run_scheduled_maintenance(
        force_organize=True,
        force_cleanup=include_cleanup,
    )
    web_log.append_log(
        "INFO" if result["ok"] else "WARNING",
        f"Manual auto-organize cycle: {result['message']}",
        "module.web:run_auto_organize_now",
    )
    return jsonify(result), (200 if result["ok"] else 400)


def _parse_chat_id(raw_value):
    """Normalize a chat_id string/int (numeric strings become int; usernames/me stay str)."""
    if isinstance(raw_value, int) and not isinstance(raw_value, bool):
        return raw_value
    text = str(raw_value or "").strip()
    if not text:
        return None
    if text.startswith("https://t.me/") or text.startswith("http://t.me/"):
        slug = text.rstrip("/").split("/")[-1]
        if slug:
            text = f"@{slug}" if not slug.startswith("@") and not slug.lstrip("-").isdigit() else slug
    if text.lstrip("-").isdigit() and (text.isdigit() or (text.startswith("-") and len(text) > 1)):
        return int(text)
    return text


def _serialize_channels() -> dict:
    app = _bound_app
    channels = []
    if app is not None and isinstance(app.chat_download_config, dict):
        lock = getattr(app, "_config_lock", None)
        if lock is not None:
            with lock:
                items = list(app.chat_download_config.items())
        else:
            items = list(app.chat_download_config.items())
        for chat_id, cfg in items:
            channels.append(
                {
                    "chat_id": chat_id,
                    "chat_id_str": str(chat_id),
                    "last_read_message_id": int(getattr(cfg, "last_read_message_id", 0) or 0),
                    "download_filter": str(getattr(cfg, "download_filter", "") or ""),
                    "upload_telegram_chat_id": (
                        str(getattr(cfg, "upload_telegram_chat_id", "") or "")
                    ),
                    "auto_sync": bool(getattr(cfg, "auto_sync", True)),
                    "ids_to_retry_count": len(getattr(cfg, "ids_to_retry", None) or []),
                    "finish_task": int(getattr(cfg, "finish_task", 0) or 0),
                    "total_task": int(getattr(cfg, "total_task", 0) or 0),
                }
            )
    return {
        "channels": channels,
        "total": len(channels),
        "can_sync": _create_task_handler is not None,
        "can_sync_all": _sync_all_handler is not None,
        "auto_sync_status": _get_auto_sync_status(),
    }


def _sync_app_chat_list(app: Application) -> None:
    """Rebuild ``app.config['chat']`` from ``app.chat_download_config`` cleanly."""
    if not isinstance(app.config, dict):
        return
    chat_list = []
    for cid, cfg in app.chat_download_config.items():
        item = {
            "chat_id": cid,
            "last_read_message_id": int(getattr(cfg, "last_read_message_id", 0) or 0),
            "auto_sync": bool(getattr(cfg, "auto_sync", True)),
        }
        dl_filter = str(getattr(cfg, "download_filter", "") or "").strip()
        if dl_filter:
            item["download_filter"] = dl_filter
        upload_cid = getattr(cfg, "upload_telegram_chat_id", None)
        if upload_cid not in (None, ""):
            item["upload_telegram_chat_id"] = upload_cid
        chat_list.append(item)
    app.config["chat"] = chat_list


def _find_channel_key(app: Application, target_id):
    """Find matching key in ``app.chat_download_config`` by value or string equality."""
    if target_id in app.chat_download_config:
        return target_id
    target_str = str(target_id)
    for key in app.chat_download_config:
        if str(key) == target_str:
            return key
    return None


@_flask_app.route("/get_channels")
@login_required
def get_channels():
    """List subscribed Telegram channels configured for download."""
    return jsonify(_serialize_channels())


@_flask_app.route("/save_channel", methods=["POST"])
@login_required
def save_channel():
    """Create or update a channel subscription in memory and config.yaml."""
    app = _bound_app
    if app is None:
        return jsonify({"ok": False, "message": "未绑定应用实例"}), 503

    payload = request.get_json(silent=True) or {}
    chat_id = _parse_chat_id(payload.get("chat_id"))
    if chat_id is None:
        return jsonify({"ok": False, "message": "请填写有效的频道 ID 或 @用户名"}), 400

    try:
        last_read = max(0, int(payload.get("last_read_message_id", 0) or 0))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "message": "last_read_message_id 必须是非负整数"}), 400

    dl_filter = str(payload.get("download_filter") or "").strip()
    upload_raw = payload.get("upload_telegram_chat_id")
    upload_cid = _parse_chat_id(upload_raw) if str(upload_raw or "").strip() else None

    original_raw = payload.get("original_chat_id")
    lock = getattr(app, "_config_lock", None)
    if lock is not None:
        lock.acquire()
    try:
        existing_key = (
            _find_channel_key(app, _parse_chat_id(original_raw))
            if original_raw not in (None, "")
            else _find_channel_key(app, chat_id)
        )

        if existing_key is not None and existing_key != chat_id:
            conflict_key = _find_channel_key(app, chat_id)
            if conflict_key is not None:
                return jsonify({"ok": False, "message": f"频道 {chat_id} 已存在于订阅列表"}), 400
            cfg = app.chat_download_config.pop(existing_key)
            app.chat_download_config[chat_id] = cfg
        elif existing_key is not None:
            cfg = app.chat_download_config[existing_key]
            chat_id = existing_key
        else:
            cfg = ChatDownloadConfig()
            cfg.need_check = True
            app.chat_download_config[chat_id] = cfg

        cfg.last_read_message_id = last_read
        cfg.download_filter = dl_filter
        cfg.upload_telegram_chat_id = upload_cid
        if "auto_sync" in payload:
            cfg.auto_sync = bool(payload["auto_sync"])

        _sync_app_chat_list(app)
        persisted = False
        try:
            persisted = app.persist_config()
        except Exception as exc:
            web_log.append_log(
                "ERROR",
                f"Failed to persist channel {chat_id} to config.yaml: {exc}",
                "module.web:save_channel",
            )
            return (
                jsonify(
                    {
                        "ok": False,
                        "message": f"内存已更新，但写入 config.yaml 失败: {exc}",
                        **_serialize_channels(),
                    }
                ),
                500,
            )
    finally:
        if lock is not None:
            lock.release()

    action = "已更新" if existing_key is not None else "已添加"
    web_log.append_log(
        "INFO",
        f"Channel subscription saved ({chat_id}, last_read={last_read}, persisted={persisted})",
        "module.web:save_channel",
    )
    return jsonify(
        {
            "ok": True,
            "persisted": persisted,
            "message": f"{action}频道订阅 {chat_id}"
            + ("（已写入 config.yaml）" if persisted else "（仅当前会话生效）"),
            **_serialize_channels(),
        }
    )


@_flask_app.route("/delete_channel", methods=["POST"])
@login_required
def delete_channel():
    """Remove a channel subscription from memory and config.yaml."""
    app = _bound_app
    if app is None:
        return jsonify({"ok": False, "message": "未绑定应用实例"}), 503

    payload = request.get_json(silent=True) or {}
    chat_id = _parse_chat_id(payload.get("chat_id"))
    if chat_id is None:
        return jsonify({"ok": False, "message": "缺少频道 ID"}), 400

    lock = getattr(app, "_config_lock", None)
    if lock is not None:
        lock.acquire()
    try:
        existing_key = _find_channel_key(app, chat_id)
        if existing_key is None:
            return jsonify({"ok": False, "message": f"未找到频道订阅 {chat_id}"}), 404

        app.chat_download_config.pop(existing_key, None)
        _sync_app_chat_list(app)
        persisted = False
        try:
            persisted = app.persist_config()
        except Exception as exc:
            return (
                jsonify(
                    {
                        "ok": False,
                        "message": f"内存已移除，但写入 config.yaml 失败: {exc}",
                        **_serialize_channels(),
                    }
                ),
                500,
            )
    finally:
        if lock is not None:
            lock.release()

    web_log.append_log(
        "INFO",
        f"Channel subscription deleted ({existing_key}, persisted={persisted})",
        "module.web:delete_channel",
    )
    return jsonify(
        {
            "ok": True,
            "persisted": persisted,
            "message": f"已删除频道订阅 {existing_key}"
            + ("（已写入 config.yaml）" if persisted else ""),
            **_serialize_channels(),
        }
    )


@_flask_app.route("/sync_channel", methods=["POST"])
@login_required
def sync_channel():
    """Trigger an immediate incremental scan for a single subscribed channel."""
    if _create_task_handler is None:
        return (
            jsonify(
                {
                    "ok": False,
                    "message": "当前为本地预览模式，未连接 Telegram 客户端；运行 python media_downloader.py 后即可立即同步频道",
                }
            ),
            503,
        )

    payload = request.get_json(silent=True) or {}
    chat_id = _parse_chat_id(payload.get("chat_id"))
    if chat_id is None:
        return jsonify({"ok": False, "message": "缺少频道 ID"}), 400

    start_id = payload.get("start_id")
    end_id = payload.get("end_id")
    dl_filter = str(payload.get("download_filter") or "").strip()

    if _bound_app is not None:
        key = _find_channel_key(_bound_app, chat_id)
        if key is not None:
            cfg = _bound_app.chat_download_config[key]
            if start_id in (None, ""):
                last_read = int(getattr(cfg, "last_read_message_id", 0) or 0)
                start_id = max(1, last_read + 1)
            if not dl_filter:
                dl_filter = str(getattr(cfg, "download_filter", "") or "").strip()

    if start_id in (None, ""):
        start_id = 1

    ok, msg, meta = _create_task_handler(
        {
            "mode": "range",
            "target": str(chat_id),
            "chat_id": str(chat_id),
            "start_id": start_id,
            "end_id": end_id,
            "download_filter": dl_filter,
        }
    )
    web_log.append_log(
        "INFO" if ok else "WARNING",
        f"Web sync_channel ({chat_id}, start_id={start_id}): {msg}",
        "module.web:sync_channel",
    )
    return jsonify({"ok": ok, "message": msg, "meta": meta}), (200 if ok else 400)


@_flask_app.route("/sync_all_channels", methods=["POST"])
@login_required
def sync_all_channels():
    """Trigger an immediate incremental sync across all auto-sync channels."""
    if _sync_all_handler is None:
        return (
            jsonify(
                {
                    "ok": False,
                    "message": "当前为本地预览模式，未连接 Telegram 客户端；运行 python media_downloader.py 后即可一键同步全部频道",
                    "auto_sync_status": _get_auto_sync_status(),
                }
            ),
            503,
        )
    ok, msg, status = _sync_all_handler()
    web_log.append_log(
        "INFO" if ok else "WARNING",
        f"Web sync_all_channels: {msg}",
        "module.web:sync_all_channels",
    )
    return (
        jsonify({"ok": ok, "message": msg, "auto_sync_status": status}),
        (200 if ok else 400),
    )


@_flask_app.route("/extract_archives_now", methods=["POST"])
@login_required
def extract_archives_now():
    """Scan the download directory and safely extract discovered archives."""
    app = _bound_app
    org = organizer.get_config()
    root_dir = (
        (org.download_root or "").strip()
        or (getattr(app, "save_path", "") if app else "")
        or os.path.join(os.path.abspath("."), "downloads")
    )
    result = archive.scan_and_extract_directory(root_dir)
    return jsonify(result), (200 if result["ok"] else 400)


# ==================== X 点赞自动下载器接口 ====================


def _require_json_auth():
    """Return a 401 JSON response for SPA /api/* endpoints when unauthenticated."""
    if _flask_app.config.get("LOGIN_DISABLED"):
        return None
    if getattr(current_user, "is_authenticated", False):
        return None
    return jsonify({"ok": False, "error": "请先登录"}), 401


def _to_unix_ts(value) -> float:
    """Convert an ISO timestamp string or numeric value into a Unix timestamp."""
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            from datetime import datetime
            return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).timestamp()
        except ValueError:
            return 0.0
    return 0.0


def _serialize_x_likes_status() -> dict:
    """Adapt x_likes.get_sync_status() to the exact WebUI XLikesSyncStatus schema."""
    raw = x_likes.get_sync_status()
    cookies = dict(raw.get("cookies") or {})
    if "updated_at" in cookies:
        cookies["updated_at"] = _to_unix_ts(cookies.get("updated_at"))
    exit_code = raw.get("last_exit_code")
    auth_error = bool(raw.get("auth_error"))
    failed = int(raw.get("failed") or 0)
    logs = list(raw.get("logs") or [])
    current_file = str(raw.get("current_file") or "")
    if not current_file and raw.get("running") and logs:
        last_line = str(logs[-1] or "").strip()
        if last_line and not last_line.startswith(("#", "[")):
            current_file = last_line
    return {
        **raw,
        "posts_found": int(raw.get("scanned_posts") or 0),
        "expected": int(raw.get("expected_files") or 0),
        "done": int(raw.get("downloaded") or 0),
        "skipped": int(raw.get("skipped") or 0),
        "failed": failed,
        "current_file": current_file,
        "logs": logs,
        "started_at": _to_unix_ts(raw.get("started_at")),
        "finished_at": _to_unix_ts(raw.get("finished_at")),
        "ok": (exit_code in (None, 0)) and not auth_error and failed == 0,
        "cookies": cookies,
    }


@_flask_app.route("/api/x_likes/status", methods=["GET"])
def x_likes_status():
    denied = _require_json_auth()
    if denied is not None:
        return denied
    return jsonify(_serialize_x_likes_status())


@_flask_app.route("/api/x_likes/sync", methods=["POST"])
def x_likes_sync():
    denied = _require_json_auth()
    if denied is not None:
        return denied
    payload = request.get_json(silent=True) or {}
    result = dict(x_likes.start_sync(payload))
    result["status"] = _serialize_x_likes_status()
    return jsonify(result), (200 if result.get("ok") else 400)


@_flask_app.route("/api/x_likes/stop", methods=["POST"])
def x_likes_stop():
    denied = _require_json_auth()
    if denied is not None:
        return denied
    result = dict(x_likes.stop_sync())
    result["status"] = _serialize_x_likes_status()
    return jsonify(result)


@_flask_app.route("/api/x_likes/cookies", methods=["POST"])
def x_likes_cookies():
    denied = _require_json_auth()
    if denied is not None:
        return denied
    payload = request.get_json(silent=True) or {}
    mode = str(payload.get("mode") or "tokens").strip().lower()
    if mode == "txt":
        result = x_likes.save_cookies_txt(str(payload.get("content") or ""))
    else:
        result = x_likes.save_cookies_from_tokens(
            str(payload.get("auth_token") or ""),
            str(payload.get("ct0") or ""),
        )
    return jsonify(result), (200 if result.get("ok") else 400)


@_flask_app.route("/api/x_likes/cookies/clear", methods=["POST"])
def x_likes_cookies_clear():
    denied = _require_json_auth()
    if denied is not None:
        return denied
    return jsonify(x_likes.clear_cookies())


@_flask_app.route("/api/x_likes/cookies/test", methods=["POST"])
def x_likes_cookies_test():
    denied = _require_json_auth()
    if denied is not None:
        return denied
    result = x_likes.test_cookies()
    return jsonify(result), (200 if result.get("ok") else 400)


@_flask_app.route("/api/x_likes/archive/import", methods=["POST"])
def x_likes_archive_import():
    denied = _require_json_auth()
    if denied is not None:
        return denied
    upload = request.files.get("file")
    if upload is None:
        return jsonify({"ok": False, "message": "请选择 .sqlite3 去重库文件"}), 400
    raw = upload.read(50 * 1024 * 1024 + 1)
    result = x_likes.import_archive_bytes(raw)
    return jsonify(result), (200 if result.get("ok") else 400)


@_flask_app.route("/api/x_likes/tweets", methods=["GET"])
def x_likes_tweets():
    denied = _require_json_auth()
    if denied is not None:
        return denied
    try:
        limit = max(1, min(int(request.args.get("limit", 50)), 200))
        offset = max(0, int(request.args.get("offset", 0)))
    except ValueError:
        return jsonify({"ok": False, "error": "分页参数无效"}), 400
    q = str(request.args.get("q") or "").strip()
    return jsonify(x_likes.list_tweets(limit=limit, offset=offset, q=q))


@_flask_app.route("/api/x_likes/tweets/export", methods=["GET"])
def x_likes_tweets_export():
    denied = _require_json_auth()
    if denied is not None:
        return denied
    csv_text = x_likes.export_tweets_csv()
    return Response(
        csv_text,
        mimetype="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="x_likes_index.csv"',
            "Cache-Control": "no-store",
        },
    )
