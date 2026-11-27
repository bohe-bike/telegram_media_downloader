"""web ui for media download"""

import logging
import os
import secrets
import threading

from flask import Flask, jsonify, redirect, request, send_from_directory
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
from module import organizer
from module.app import Application
from module.download_stat import (
    DownloadState,
    get_download_result,
    get_download_state,
    get_total_download_speed,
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
