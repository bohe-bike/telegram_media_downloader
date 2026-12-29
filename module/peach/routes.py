#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Peach 媒体库管理 Flask Blueprint（/api/peach/*）与无框架纯 Python 校验/分发辅助函数。"""

from __future__ import annotations

import functools
import json
import sqlite3
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import urlsplit

from .service import PeachService, PreviewChanged, get_service
from .transfer import ScanProgress

MAX_JSON_BYTES = 1024 * 1024

ACTION_BOOL_FIELDS: Tuple[str, ...] = (
    "execute",
    "clean_names",
    "skip_exact_dups",
    "cleanup_empty_subdirs",
    "create_missing_nfo",
    "backup_nfo",
    "force_recheck",
    "force_full",
    "review_codes",
    "exclude_copy",
    "confirm_scope",
)

SCAN_ACTION_METHODS: Dict[str, str] = {
    "maintenance": "check_maintenance",
    "organize": "organize",
    "clean-tags": "clean_tags",
    "cleanup": "clean_media",
    "inbox": "scan_inbox",
    "inbox-execute": "execute_inbox",
    "library": "scan_library",
    "library-execute": "execute_library",
}

_auth_checker: Optional[Callable[[], bool]] = None

try:
    from flask import Blueprint, Response, current_app, jsonify, request, send_file

    HAS_FLASK = True
except ImportError:  # pragma: no cover - 无 Flask 环境仅保留纯 Python 辅助函数
    Blueprint = None  # type: ignore[assignment]
    Response = None  # type: ignore[assignment]
    current_app = None  # type: ignore[assignment]
    jsonify = None  # type: ignore[assignment]
    request = None  # type: ignore[assignment]
    send_file = None  # type: ignore[assignment]
    HAS_FLASK = False


class _UnsupportedMediaType(Exception):
    """非 application/json 请求体时抛出，映射为 HTTP 415。"""


def register_auth_checker(fn: Optional[Callable[[], bool]]) -> None:
    """注册可选的鉴权检查回调；返回 True 表示已认证，传 None 恢复 flask_login 默认检查。"""
    global _auth_checker
    _auth_checker = fn


def _is_authenticated() -> bool:
    if _auth_checker is not None:
        return bool(_auth_checker())
    try:
        from flask_login import current_user
    except ImportError:
        return False
    try:
        return bool(getattr(current_user, "is_authenticated", False))
    except AttributeError:
        return False


def validate_origin(origin: Optional[str], host: Optional[str]) -> bool:
    """校验 POST 请求的 Origin 头是否与请求 Host 同源。无 Origin 头时放行。"""
    if not origin:
        return True
    parsed = urlsplit(origin)
    if not parsed.netloc or not host:
        return False
    return parsed.netloc.lower() == host.strip().lower()


def validate_action_body(body: Any) -> Dict[str, Any]:
    """校验操作请求体为 JSON 对象，且所有已知布尔开关字段均为严格 bool 类型。"""
    if not isinstance(body, dict):
        raise ValueError("请求应为 JSON 对象")
    for key in ACTION_BOOL_FIELDS:
        if key in body and not isinstance(body[key], bool):
            raise ValueError(f"{key} 应为布尔值")
    return body


def parse_json_body(raw: bytes, *, content_length: Optional[int] = None) -> Dict[str, Any]:
    """解析并校验 POST JSON 请求体（<= 1 MiB 且必须为 JSON 对象）。"""
    if content_length is not None and (content_length < 0 or content_length > MAX_JSON_BYTES):
        raise ValueError("请求超过 1 MiB")
    if len(raw) > MAX_JSON_BYTES:
        raise ValueError("请求超过 1 MiB")
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"JSON 格式无效: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("请求应为 JSON 对象")
    return data


def parse_pagination_args(offset_raw: Any, limit_raw: Any) -> Tuple[int, int]:
    """解析预览列表分页参数，默认 offset=0、limit=100（limit 限制在 1..500）。"""
    def _to_int(value: Any, default: int) -> int:
        if value is None or value == "":
            return default
        if isinstance(value, bool):
            raise ValueError("分页参数无效")
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("分页参数无效") from exc

    offset = max(0, _to_int(offset_raw, 0))
    limit = max(1, min(_to_int(limit_raw, 100), 500))
    return offset, limit


def dispatch_scan_action(svc: PeachService, kind: str, body: Any) -> Tuple[Dict[str, Any], int]:
    """统一分发扫描/执行动作，处理 maintenance 禁止 execute、后台任务与同步执行。

    返回 ``(payload, status_code)``：
    - maintenance 且 ``execute`` 为 True：返回 ``({"error": ...}, 400)``
    - ``background is True`` 且启动成功：返回 ``({"task_id": ..., "reused": ...}, 202)``
    - ``background is True`` 且已有其他任务运行中：返回 ``({"error": ...}, 409)``
    - 同步执行成功：返回 ``(result, 200)``

    输入校验错误（如布尔字段错误、未知 kind）及服务层异常（PreviewChanged / ValueError /
    OSError / sqlite3.Error）直接向上抛出，由路由层统一映射为 HTTP 状态码。
    """
    validated = validate_action_body(body)
    method_name = SCAN_ACTION_METHODS.get(kind)
    if method_name is None:
        raise ValueError(f"未知任务类型: {kind}")
    if kind == "maintenance" and validated.get("execute"):
        return {"error": "维护检查仅支持只读核对，请在 Peach 内确认清理"}, 400
    if kind == "library" and validated.get("execute"):
        return {"error": "库内扫描仅支持只读清单核对"}, 400

    action = getattr(svc, method_name)
    if validated.get("background") is True:
        task_id, reused = svc.start_scan(kind, action, validated)
        if not task_id:
            return {"error": "已有其他任务运行中，请等待完成或先取消"}, 409
        return {"task_id": task_id, "reused": reused}, 202

    with svc.task_lock:
        result = action(validated, ScanProgress())
    return result, 200


if HAS_FLASK:
    peach_bp = Blueprint("peach", __name__, url_prefix="/api/peach")

    def _read_json_body() -> Dict[str, Any]:
        content_length = request.content_length
        if content_length is not None and (content_length < 0 or content_length > MAX_JSON_BYTES):
            raise ValueError("请求超过 1 MiB")
        raw = request.stream.read(MAX_JSON_BYTES + 1)
        mimetype = request.mimetype or ""
        if raw and mimetype != "application/json":
            raise _UnsupportedMediaType("请使用 application/json")
        if not raw and mimetype and mimetype != "application/json":
            raise _UnsupportedMediaType("请使用 application/json")
        return parse_json_body(raw, content_length=content_length)

    def _json_errors(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return fn(*args, **kwargs)
            except PreviewChanged as exc:
                return jsonify({"error": str(exc)}), 409
            except _UnsupportedMediaType as exc:
                return jsonify({"error": str(exc)}), 415
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
            except (OSError, sqlite3.Error, RuntimeError) as exc:
                return jsonify({"error": str(exc)}), 500

        return wrapper

    @peach_bp.before_request
    def _peach_before_request() -> Any:
        if not current_app.config.get("LOGIN_DISABLED") and not _is_authenticated():
            return jsonify({"error": "请先登录"}), 401
        if request.method == "POST":
            origin = request.headers.get("Origin")
            if not validate_origin(origin, request.host):
                return jsonify({"error": "请从控制台所在地址提交操作"}), 403
        return None

    @peach_bp.after_request
    def _peach_after_request(response: Any) -> Any:
        if not (
            "Cache-Control" in response.headers
            and "/library/items/" in request.path
            and request.path.endswith("/thumbnail")
        ):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @peach_bp.route("/workbench", methods=["GET"])
    @_json_errors
    def workbench() -> Any:
        return jsonify(get_service().build_workbench_payload())

    @peach_bp.route("/workbench/step", methods=["POST"])
    @_json_errors
    def workbench_step() -> Any:
        body = _read_json_body()
        return jsonify(get_service().mark_workbench_step(str(body.get("step", ""))))

    @peach_bp.route("/status", methods=["GET"])
    @_json_errors
    def status() -> Any:
        return jsonify(get_service().get_status_payload())

    @peach_bp.route("/storage/probe", methods=["GET"])
    @_json_errors
    def storage_probe() -> Any:
        svc = get_service()
        if svc.active_scan() is not None:
            return jsonify({"error": "当前有任务运行中，请结束后再探测同卷硬链接能力"}), 409
        return jsonify(svc.probe_storage())

    @peach_bp.route("/tasks", methods=["GET"])
    @_json_errors
    def tasks() -> Any:
        return jsonify(get_service().list_tasks())

    @peach_bp.route("/tasks/<task_id>", methods=["GET"])
    @_json_errors
    def task_detail(task_id: str) -> Any:
        snapshot = get_service().get_task_snapshot(task_id)
        if snapshot is None:
            return jsonify({"error": "任务记录不存在或已过期"}), 404
        return jsonify(snapshot)

    @peach_bp.route("/tasks/<task_id>/cancel", methods=["POST"])
    @_json_errors
    def task_cancel(task_id: str) -> Any:
        _read_json_body()
        if get_service().cancel_task(task_id):
            return jsonify({"ok": True, "id": task_id, "status": "cancelling"})
        return jsonify({"error": "没有正在运行的对应任务"}), 404

    @peach_bp.route("/previews/<slot>/items", methods=["GET"])
    @_json_errors
    def preview_items(slot: str) -> Any:
        offset, limit = parse_pagination_args(
            request.args.get("offset"),
            request.args.get("limit"),
        )
        category = request.args.get("category", "") if slot == "organize" else ""
        return jsonify(
            get_service().get_preview_items(slot, offset=offset, limit=limit, category=category)
        )

    @peach_bp.route("/previews/organize/videos", methods=["GET"])
    @_json_errors
    def preview_organize_videos() -> Any:
        category = request.args.get("category", "")
        return jsonify(get_service().get_preview_video_groups("organize", category=category))

    @peach_bp.route("/organize/latest", methods=["GET"])
    @_json_errors
    def organize_latest() -> Any:
        return jsonify(get_service().get_latest_organize())

    @peach_bp.route("/organize", methods=["POST"])
    @_json_errors
    def organize_route() -> Any:
        payload, code = dispatch_scan_action(get_service(), "organize", _read_json_body())
        return jsonify(payload), code

    @peach_bp.route("/cleanup", methods=["POST"])
    @_json_errors
    def cleanup_route() -> Any:
        payload, code = dispatch_scan_action(get_service(), "cleanup", _read_json_body())
        return jsonify(payload), code

    @peach_bp.route("/clean-tags", methods=["POST"])
    @_json_errors
    def clean_tags_route() -> Any:
        payload, code = dispatch_scan_action(get_service(), "clean-tags", _read_json_body())
        return jsonify(payload), code

    @peach_bp.route("/maintenance", methods=["POST"])
    @_json_errors
    def maintenance_run() -> Any:
        payload, code = dispatch_scan_action(get_service(), "maintenance", _read_json_body())
        return jsonify(payload), code

    @peach_bp.route("/maintenance", methods=["GET"])
    @_json_errors
    def maintenance_info() -> Any:
        return jsonify(get_service().get_maintenance_payload())

    @peach_bp.route("/trash", methods=["GET"])
    @_json_errors
    def trash_list() -> Any:
        return jsonify(get_service().get_trash_payload())

    @peach_bp.route("/restore", methods=["POST"])
    @_json_errors
    def restore_trash_route() -> Any:
        body = _read_json_body()
        return jsonify(get_service().restore_trash(str(body.get("id", ""))))

    @peach_bp.route("/undo-logs", methods=["GET"])
    @_json_errors
    def undo_logs() -> Any:
        return jsonify(get_service().get_undo_logs())

    @peach_bp.route("/undo", methods=["POST"])
    @_json_errors
    def undo_route() -> Any:
        body = _read_json_body()
        result = get_service().run_undo_log(str(body.get("log_name", "")))
        status_code = 409 if (result.get("batch_running") or result.get("blocked_by")) else 200
        return jsonify(result), status_code

    @peach_bp.route("/rules", methods=["GET"])
    @_json_errors
    def rules_get() -> Any:
        try:
            return jsonify(get_service().get_rules())
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500

    @peach_bp.route("/rules", methods=["POST"])
    @_json_errors
    def rules_save() -> Any:
        body = _read_json_body()
        return jsonify(get_service().save_rules(body))

    def _valid_inbox_id(item_id: str) -> bool:
        return bool(item_id) and len(item_id) <= 40 and all(c in "0123456789abcdef" for c in item_id)

    @peach_bp.route("/inbox/scan", methods=["POST"])
    @_json_errors
    def inbox_scan() -> Any:
        payload, code = dispatch_scan_action(get_service(), "inbox", _read_json_body())
        return jsonify(payload), code

    @peach_bp.route("/inbox/groups", methods=["GET"])
    @_json_errors
    def inbox_groups() -> Any:
        view = request.args.get("view", "dir")
        dir_filter = request.args.get("dir", "")
        status_filter = request.args.get("status", "")
        try:
            sample_seed = max(0, int(request.args.get("sample_seed", "0") or 0))
        except ValueError:
            sample_seed = 0
        return jsonify(
            get_service().get_inbox_groups(
                view=view,
                dir_filter=dir_filter,
                status_filter=status_filter,
                sample_seed=sample_seed,
            )
        )

    @peach_bp.route("/inbox/items", methods=["GET"])
    @_json_errors
    def inbox_items() -> Any:
        offset, limit = parse_pagination_args(
            request.args.get("offset"),
            request.args.get("limit"),
        )
        return jsonify(
            get_service().get_inbox_items(
                view=request.args.get("view", "dir"),
                dir_filter=request.args.get("dir", ""),
                group_key=request.args.get("group_key", ""),
                status_filter=request.args.get("status", ""),
                offset=offset,
                limit=limit,
            )
        )

    @peach_bp.route("/inbox/items/<item_id>/thumbnail", methods=["GET"])
    @_json_errors
    def inbox_item_thumbnail(item_id: str) -> Any:
        if not _valid_inbox_id(item_id):
            return jsonify({"error": "非法条目 ID"}), 400
        try:
            slot = max(0, min(int(request.args.get("slot", "0") or 0), 2))
        except ValueError:
            slot = 0
        thumb = get_service().get_inbox_item_thumbnail(item_id, slot=slot)
        if thumb is None:
            return jsonify({"error": "无法生成缩略图"}), 404
        return Response(thumb[0], mimetype=thumb[1])

    @peach_bp.route("/inbox/items/<item_id>/preview", methods=["GET"])
    @_json_errors
    def inbox_item_preview(item_id: str) -> Any:
        if not _valid_inbox_id(item_id):
            return jsonify({"error": "非法条目 ID"}), 400
        file_path = get_service().get_inbox_item_video_path(item_id)
        return send_file(str(file_path), conditional=True)

    @peach_bp.route("/inbox/draft", methods=["POST"])
    @_json_errors
    def inbox_draft() -> Any:
        return jsonify(get_service().save_inbox_draft(_read_json_body()))

    @peach_bp.route("/inbox/preview", methods=["POST"])
    @_json_errors
    def inbox_preview() -> Any:
        return jsonify(get_service().preview_inbox(_read_json_body()))

    @peach_bp.route("/inbox/previews/<preview_id>/items", methods=["GET"])
    @_json_errors
    def inbox_preview_items(preview_id: str) -> Any:
        safe_id = str(preview_id or "").strip()
        if (
            not safe_id.startswith("inbox-")
            or len(safe_id) > 80
            or not all(c.isalnum() or c in "-_" for c in safe_id)
        ):
            return jsonify({"error": "非法预览 ID"}), 400
        offset, limit = parse_pagination_args(
            request.args.get("offset"),
            request.args.get("limit"),
        )
        status_filter = request.args.get("status", "")
        return jsonify(
            get_service().get_inbox_preview_items(
                safe_id,
                offset=offset,
                limit=limit,
                status_filter=status_filter,
            )
        )

    @peach_bp.route("/inbox/execute", methods=["POST"])
    @_json_errors
    def inbox_execute() -> Any:
        body = _read_json_body()
        svc = get_service()
        preview_id = str(body.get("preview_id") or "").strip()
        if not preview_id:
            return jsonify({"error": "请先生成待整理移动预览后再执行"}), 400
        existing = svc.task_store.get_inbox_execution(preview_id)
        if existing is not None:
            if existing.get("status") == "running":
                return jsonify({
                    "task_id": existing.get("task_id", ""),
                    "reused": True,
                    "already_executed": True,
                }), 202
            if existing.get("status") == "failed":
                return jsonify({
                    "already_executed": True,
                    "task_id": existing.get("task_id", ""),
                    "status": "failed",
                    "error": "该预览上次执行异常中断，请先刷新并检查回滚记录后重新预览",
                }), 409
            return jsonify({
                "already_executed": True,
                "task_id": existing.get("task_id", ""),
                "status": existing.get("status", ""),
                "result": existing.get("result"),
            }), 200
        payload_body = dict(body)
        payload_body["execute"] = True
        payload, code = dispatch_scan_action(svc, "inbox-execute", payload_body)
        return jsonify(payload), code

    @peach_bp.route("/library/scan", methods=["POST"])
    @_json_errors
    def library_scan() -> Any:
        body = _read_json_body()
        if "background" not in body:
            body["background"] = True
        elif not isinstance(body["background"], bool):
            raise ValueError("background 应为布尔值")
        payload, code = dispatch_scan_action(get_service(), "library", body)
        return jsonify(payload), code

    @peach_bp.route("/library/batches", methods=["GET"])
    @_json_errors
    def library_batches() -> Any:
        return jsonify(get_service().get_library_batches())

    @peach_bp.route("/library/groups", methods=["GET"])
    @_json_errors
    def library_groups() -> Any:
        offset, limit = parse_pagination_args(
            request.args.get("offset"),
            request.args.get("limit") or "50",
        )
        try:
            sample_seed = max(0, int(request.args.get("sample_seed", "0") or 0))
        except ValueError:
            sample_seed = 0
        return jsonify(
            get_service().get_library_groups(
                view=request.args.get("view", "dir"),
                category=request.args.get("category", ""),
                dir_filter=request.args.get("dir", ""),
                batch_filter=request.args.get("batch", ""),
                review_status=request.args.get("review_status", ""),
                code_status=request.args.get("code_status", ""),
                manual=request.args.get("manual", ""),
                preset=request.args.get("preset", ""),
                sample_seed=sample_seed,
                offset=offset,
                limit=limit,
            )
        )

    @peach_bp.route("/library/items", methods=["GET"])
    @_json_errors
    def library_items() -> Any:
        offset, limit = parse_pagination_args(
            request.args.get("offset"),
            request.args.get("limit") or "50",
        )
        return jsonify(
            get_service().get_library_items(
                view=request.args.get("view", "dir"),
                category=request.args.get("category", ""),
                dir_filter=request.args.get("dir", ""),
                batch_filter=request.args.get("batch", ""),
                review_status=request.args.get("review_status", ""),
                code_status=request.args.get("code_status", ""),
                manual=request.args.get("manual", ""),
                preset=request.args.get("preset", ""),
                group_key=request.args.get("group_key", ""),
                offset=offset,
                limit=limit,
            )
        )

    @peach_bp.route("/library/items/<item_id>/thumbnail", methods=["GET"])
    @_json_errors
    def library_item_thumbnail(item_id: str) -> Any:
        if not _valid_inbox_id(item_id):
            return jsonify({"error": "非法条目 ID"}), 400
        try:
            slot = max(0, min(int(request.args.get("slot", "0") or 0), 2))
        except ValueError:
            slot = 0
        thumb = get_service().get_library_item_thumbnail(item_id, slot=slot)
        if thumb is None:
            return jsonify({"error": "无法生成缩略图"}), 404
        resp = Response(thumb[0], mimetype=thumb[1])
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Cache-Control"] = "private, max-age=3600"
        return resp

    @peach_bp.route("/library/items/<item_id>/preview", methods=["GET"])
    @_json_errors
    def library_item_preview(item_id: str) -> Any:
        if not _valid_inbox_id(item_id):
            return jsonify({"error": "非法条目 ID"}), 400
        file_path = get_service().get_library_item_video_path(item_id)
        return send_file(str(file_path), conditional=True)

    @peach_bp.route("/library/draft", methods=["POST"])
    @_json_errors
    def library_draft() -> Any:
        return jsonify(get_service().save_library_draft(_read_json_body()))

    @peach_bp.route("/library/decisions", methods=["POST"])
    @_json_errors
    def library_decisions() -> Any:
        body = _read_json_body()
        payload: Dict[str, Any] = {
            "action": "set_decision",
            "item_ids": body.get("item_ids"),
            "decision": body.get("decision", ""),
            "note": body.get("note", ""),
        }
        if "version" in body:
            payload["version"] = body["version"]
        if "revision" in body:
            payload["revision"] = body["revision"]
        return jsonify(get_service().save_library_draft(payload))

    @peach_bp.route("/library/preview", methods=["POST"])
    @_json_errors
    def library_preview() -> Any:
        return jsonify(get_service().preview_library(_read_json_body()))

    @peach_bp.route("/library/previews/<preview_id>/items", methods=["GET"])
    @_json_errors
    def library_preview_items(preview_id: str) -> Any:
        safe_id = str(preview_id or "").strip()
        if (
            not safe_id.startswith("library-")
            or len(safe_id) > 80
            or not all(c.isalnum() or c in "-_" for c in safe_id)
        ):
            return jsonify({"error": "非法预览 ID"}), 400
        offset, limit = parse_pagination_args(
            request.args.get("offset"),
            request.args.get("limit"),
        )
        status_filter = request.args.get("status", "")
        return jsonify(
            get_service().get_library_preview_items(
                safe_id,
                offset=offset,
                limit=limit,
                status_filter=status_filter,
            )
        )

    @peach_bp.route("/library/execute", methods=["POST"])
    @_json_errors
    def library_execute() -> Any:
        body = _read_json_body()
        svc = get_service()
        preview_id = str(body.get("preview_id") or "").strip()
        if not preview_id:
            return jsonify({"error": "请先生成库内整理移动预览后再执行"}), 400
        existing = svc.task_store.get_library_execution(preview_id)
        if existing is not None:
            if existing.get("status") == "running":
                return jsonify({
                    "task_id": existing.get("task_id", ""),
                    "reused": True,
                    "already_executed": True,
                }), 202
            if existing.get("status") == "failed":
                return jsonify({
                    "already_executed": True,
                    "task_id": existing.get("task_id", ""),
                    "status": "failed",
                    "error": "该预览上次执行异常中断，请先刷新并检查回滚记录后重新预览",
                }), 409
            return jsonify({
                "already_executed": True,
                "task_id": existing.get("task_id", ""),
                "status": existing.get("status", ""),
                "result": existing.get("result"),
            }), 200
        payload_body = dict(body)
        payload_body["execute"] = True
        payload, code = dispatch_scan_action(svc, "library-execute", payload_body)
        return jsonify(payload), code
else:  # pragma: no cover - 无 Flask 环境
    peach_bp = None  # type: ignore[assignment]


__all__ = [
    "ACTION_BOOL_FIELDS",
    "HAS_FLASK",
    "MAX_JSON_BYTES",
    "SCAN_ACTION_METHODS",
    "dispatch_scan_action",
    "parse_json_body",
    "parse_pagination_args",
    "peach_bp",
    "register_auth_checker",
    "validate_action_body",
    "validate_origin",
]
