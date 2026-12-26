"""Downloads media from telegram."""
import asyncio
import logging
import os
import shutil
import time
from typing import Dict, List, Optional, Tuple, Union

import pyrogram
from loguru import logger
from pyrogram.types import Audio, Document, Photo, Video, VideoNote, Voice

from module import archive, disk_guard, history_store, notifier, organizer, tg_auth, web_log
from module.app import Application, ChatDownloadConfig, DownloadStatus, TaskNode
from module.bot import start_download_bot, stop_download_bot
from module.download_stat import (
    DownloadState,
    clear_download_cancelled,
    finish_download_status,
    get_download_state,
    is_download_cancelled,
    mark_download_retrying,
    set_download_task_status,
    update_download_status,
)
from module.get_chat_history_v2 import get_chat_history_v2
from module.language import _t
from module.pyrogram_extension import (
    HookClient,
    fetch_message,
    get_extension,
    parse_link,
    record_download_status,
    report_bot_download_status,
    set_max_concurrent_transmissions,
    set_meta_data,
    update_cloud_upload_stat,
    upload_telegram_chat,
)
from module.web import (
    init_web,
    register_auto_sync_status_provider,
    register_create_task_handler,
    register_retry_handler,
    register_sync_all_handler,
)
from utils.format import truncate_filename, validate_title
from utils.log import LogFilter
from utils.meta import print_meta
from utils.meta_data import MetaData

logging.basicConfig(
    level=logging.INFO,
    format="%(message)s",
    datefmt="[%X]",
    force=True,
)

CONFIG_NAME = "config.yaml"
DATA_FILE_NAME = "data.yaml"
APPLICATION_NAME = "media_downloader"
app = Application(CONFIG_NAME, DATA_FILE_NAME, APPLICATION_NAME)


class DownloadSizeMismatch(Exception):
    """Raised when downloaded file size doesn't match expected media size."""


async def _download_media_with_timeout(
    client: pyrogram.client.Client,
    message: pyrogram.types.Message,
    file_name: str,
    message_id: int,
    ui_file_name: str,
    task_start_time: float,
    node: TaskNode,
    chat_title: str = "",
) -> Optional[str]:
    """Download media and optionally cap how long a single task can run."""

    download_coro = client.download_media(
        message,
        file_name=file_name,
        progress=update_download_status,
        progress_args=(
            message_id,
            ui_file_name,
            task_start_time,
            node,
            client,
            chat_title,
        ),
    )

    if app.download_media_timeout <= 0:
        return await download_coro

    return await asyncio.wait_for(download_coro, timeout=app.download_media_timeout)


queue: asyncio.Queue = asyncio.Queue()
RETRY_TIME_OUT = 3
MAX_DOWNLOAD_ATTEMPTS = 3

logging.getLogger("pyrogram.session.session").addFilter(LogFilter())
logging.getLogger("pyrogram.client").addFilter(LogFilter())
logging.getLogger("asyncio").addFilter(LogFilter())

logging.getLogger("pyrogram").setLevel(logging.WARNING)
logging.getLogger("asyncio").setLevel(logging.ERROR)


def _check_download_finish(media_size: int, download_path: str, ui_file_name: str):
    """Check download task if finish

    Parameters
    ----------
    media_size: int
        The size of the downloaded resource
    download_path: str
        Resource download hold path
    ui_file_name: str
        Really show file name

    """
    download_size = os.path.getsize(download_path)
    # When Telegram does not report the media size we cannot validate the
    # transfer; trust the downloaded file instead of deleting a good download.
    if media_size and media_size != download_size:
        logger.warning(
            f"{_t('Media downloaded with wrong size')}: "
            f"{download_size}, {_t('actual')}: "
            f"{media_size}, {_t('file name')}: {ui_file_name}"
        )
        os.remove(download_path)
        raise DownloadSizeMismatch()
    logger.success(f"{_t('Successfully downloaded')} - {ui_file_name}")


def _move_to_download_path(temp_download_path: str, download_path: str):
    """Move file to download path

    Parameters
    ----------
    temp_download_path: str
        Temporary download path

    download_path: str
        Download path

    """

    directory, _ = os.path.split(download_path)
    os.makedirs(directory, exist_ok=True)
    shutil.move(temp_download_path, download_path)


def _check_timeout(retry: int, _: int):
    """Return whether the current download attempt is the last one.

    Parameters
    ----------
    retry: int
        Retry download message times

    message_id: int
        Try to download message 's id

    """
    return retry >= MAX_DOWNLOAD_ATTEMPTS - 1


def _retry_delay(retry: int) -> int:
    """Return the exponential backoff delay before the next local retry."""

    return RETRY_TIME_OUT * (2**retry)


async def _fetch_message_with_retry(
    client: pyrogram.client.Client,
    message: pyrogram.types.Message,
) -> pyrogram.types.Message:
    """Refresh a message, retrying transient Telegram and network failures."""

    last_error: Optional[Exception] = None
    for retry in range(MAX_DOWNLOAD_ATTEMPTS):
        try:
            refreshed_message = await fetch_message(client, message)
            if not refreshed_message or getattr(refreshed_message, "empty", False):
                raise LookupError("message is unavailable")
            return refreshed_message
        except (pyrogram.errors.Unauthorized, pyrogram.errors.Forbidden):
            raise
        except pyrogram.errors.FloodWait as wait_err:
            last_error = wait_err
            if _check_timeout(retry, message.id):
                break
            wait_seconds = max(wait_err.value, 0)
            logger.warning(
                "Message[{}]: FloodWait {} while refreshing, retrying.",
                message.id,
                wait_seconds,
            )
            await asyncio.sleep(wait_seconds)
        except Exception as error:
            last_error = error
            if _check_timeout(retry, message.id):
                break
            wait_seconds = _retry_delay(retry)
            logger.warning(
                "Message[{}]: refresh failed ({}), retrying in {} seconds.",
                message.id,
                _format_exception_reason(error),
                wait_seconds,
            )
            await asyncio.sleep(wait_seconds)

    if last_error:
        raise last_error
    raise RuntimeError("message refresh failed")


def _format_size(file_size: int) -> str:
    """Format file size for concise log output."""

    size = float(file_size or 0)
    units = ("B", "KB", "MB", "GB", "TB")
    unit_index = 0
    while size >= 1024 and unit_index < len(units) - 1:
        size /= 1024
        unit_index += 1
    if unit_index == 0:
        return f"{int(size)} {units[unit_index]}"
    return f"{size:.1f} {units[unit_index]}"


def _format_exception_reason(error: Exception) -> str:
    """Format exception details into a short one-line reason."""

    text = str(error).strip()
    error_name = type(error).__name__
    if not text or text == error_name:
        return error_name
    return f"{error_name}: {text}"


def _get_message_log_meta(
    message: pyrogram.types.Message,
) -> Tuple[str, str, int]:
    """Extract a stable media summary for task logging."""

    media_type = "message"
    display_name = f"message_{message.id}"
    file_size = 0

    for current_type in (
        "audio",
        "document",
        "photo",
        "video",
        "voice",
        "animation",
        "video_note",
    ):
        media = getattr(message, current_type, None)
        if media is None:
            continue
        media_type = current_type
        raw_name = getattr(media, "file_name", None) or f"{current_type}_{message.id}"
        display_name = os.path.basename(raw_name)
        file_size = getattr(media, "file_size", 0) or 0
        break

    if app.hide_file_name:
        _, ext = os.path.splitext(display_name)
        display_name = f"****{ext}" if ext else "****"

    return media_type, display_name, file_size


def _get_display_file_name(
    message: pyrogram.types.Message,
    file_name: Optional[str],
) -> str:
    """Normalize the file name displayed in queue/start/finish logs."""

    media_type, fallback_name, _ = _get_message_log_meta(message)
    if not file_name:
        return fallback_name

    base_name = os.path.basename(file_name)
    if app.hide_file_name:
        _, ext = os.path.splitext(base_name)
        return f"****{ext}" if ext else "****"
    if base_name:
        return base_name
    return fallback_name or f"{media_type}_{message.id}"


def _log_download_task_event(
    event: str,
    message: pyrogram.types.Message,
    node: TaskNode,
    file_name: Optional[str] = None,
    file_size: Optional[int] = None,
    download_status: Optional[DownloadStatus] = None,
    elapsed_seconds: Optional[float] = None,
    detail: Optional[str] = None,
):
    """Write a concise task lifecycle log line."""

    media_type, default_display_name, default_file_size = _get_message_log_meta(message)
    display_name = _get_display_file_name(message, file_name) or default_display_name
    display_size = file_size if file_size is not None else default_file_size
    attempt = node.failed_download_retry_count.get(message.id, 0) + 1

    parts = [
        f"{event} Message[{message.id}]",
        f"chat={node.chat_id}",
        f"type={media_type}",
        f"size={_format_size(display_size)}",
        f"file={display_name}",
        f"attempt={attempt}",
    ]

    if download_status is not None:
        status_name = {
            DownloadStatus.SuccessDownload: "success",
            DownloadStatus.FailedDownload: "failed",
            DownloadStatus.SkipDownload: "skip",
            DownloadStatus.Downloading: "downloading",
        }.get(download_status, str(download_status))
        parts.append(f"status={status_name}")

    if elapsed_seconds is not None:
        parts.append(f"elapsed={elapsed_seconds:.1f}s")

    if detail:
        parts.append(f"reason={detail}")

    text = " ".join(parts)
    if download_status is DownloadStatus.FailedDownload:
        logger.warning(text)
    else:
        logger.info(text)


def _can_download(_type: str, file_formats: dict, file_format: Optional[str]) -> bool:
    """
    Check if the given file format can be downloaded.

    Parameters
    ----------
    _type: str
        Type of media object.
    file_formats: dict
        Dictionary containing the list of file_formats
        to be downloaded for `audio`, `document` & `video`
        media types
    file_format: str
        Format of the current file to be downloaded.

    Returns
    -------
    bool
        True if the file format can be downloaded else False.
    """
    if _type in ["audio", "document", "video"]:
        allowed_formats: list = file_formats[_type]
        if file_format not in allowed_formats and allowed_formats and allowed_formats[0] != "all":
            return False
    return True


def _is_exist(file_path: str) -> bool:
    """
    Check if a file exists and it is not a directory.

    Parameters
    ----------
    file_path: str
        Absolute path of the file to be checked.

    Returns
    -------
    bool
        True if the file exists else False.
    """
    return not os.path.isdir(file_path) and os.path.exists(file_path)


def _cleanup_temp_download(temp_download_path: Optional[str]):
    """Remove a partial transfer before the next retry."""
    if not temp_download_path:
        return
    try:
        if not _is_exist(temp_download_path):
            return
        os.remove(temp_download_path)
    except Exception as error:
        logger.warning(
            "Could not remove partial download {}: {}",
            temp_download_path,
            _format_exception_reason(error),
        )


# pylint: disable = R0912


def _get_chat_display_name(
    chat_id: Union[int, str], message: pyrogram.types.Message
) -> str:
    """Return the display name of the chat a message belongs to.

    Messages read from a channel or group use that chat's title. Media sent or
    forwarded to the bot lives in a private chat, which has no title, so the
    original forwarded source is used instead of falling back to the private
    chat id (which would merge files from every source channel into one
    folder).
    """
    if message.chat and getattr(message.chat, "title", None):
        return f"{message.chat.title}"

    forward_chat = getattr(message, "forward_from_chat", None)
    if forward_chat and getattr(forward_chat, "title", None):
        return f"{forward_chat.title}"

    forward_user = getattr(message, "forward_from", None)
    if forward_user:
        name = " ".join(
            part
            for part in (
                getattr(forward_user, "first_name", None),
                getattr(forward_user, "last_name", None),
            )
            if part
        )
        return name or f"{forward_user.id}"

    forward_sender_name = getattr(message, "forward_sender_name", None)
    if forward_sender_name:
        return f"{forward_sender_name}"

    return f"{chat_id}"


def _get_message_dirname(
    chat_id: Union[int, str], message: pyrogram.types.Message
) -> str:
    """Return the folder name used to group a message's downloaded files."""
    return validate_title(_get_chat_display_name(chat_id, message))


async def _get_media_meta(
    chat_id: Union[int, str],
    message: pyrogram.types.Message,
    media_obj: Union[Audio, Document, Photo, Video, VideoNote, Voice],
    _type: str,
) -> Tuple[str, str, Optional[str]]:
    """Extract file name and file id from media object.

    Parameters
    ----------
    media_obj: Union[Audio, Document, Photo, Video, VideoNote, Voice]
        Media object to be extracted.
    _type: str
        Type of media object.

    Returns
    -------
    Tuple[str, str, Optional[str]]
        file_name, file_format
    """
    if _type in ["audio", "document", "video"]:
        # pylint: disable = C0301
        file_format: Optional[str] = media_obj.mime_type.split("/")[-1]  # type: ignore
    else:
        file_format = None

    file_name = None
    temp_file_name = None
    dirname = _get_message_dirname(chat_id, message)

    if message.date:
        datetime_dir_name = message.date.strftime(app.date_format)
    else:
        datetime_dir_name = "0"

    if _type in ["voice", "video_note"]:
        # pylint: disable = C0209
        file_format = media_obj.mime_type.split("/")[-1]  # type: ignore
        file_save_path = app.get_file_save_path(_type, dirname, datetime_dir_name)
        file_name = "{} - {}_{}.{}".format(
            message.id,
            _type,
            media_obj.date.isoformat(),  # type: ignore
            file_format,
        )
        file_name = validate_title(file_name)
        temp_file_name = os.path.join(app.temp_save_path, dirname, file_name)

        file_name = os.path.join(file_save_path, file_name)
    else:
        file_name = getattr(media_obj, "file_name", None)
        caption = getattr(message, "caption", None)

        file_name_suffix = ".unknown"
        if not file_name:
            file_name_suffix = get_extension(
                media_obj.file_id, getattr(media_obj, "mime_type", "")
            )
        else:
            # file_name = file_name.split(".")[0]
            _, file_name_without_suffix = os.path.split(os.path.normpath(file_name))
            file_name, file_name_suffix = os.path.splitext(file_name_without_suffix)
            if not file_name_suffix:
                file_name_suffix = get_extension(
                    media_obj.file_id, getattr(media_obj, "mime_type", "")
                )

        if caption:
            caption = validate_title(caption)
            app.set_caption_name(chat_id, message.media_group_id, caption)
            app.set_caption_entities(
                chat_id, message.media_group_id, message.caption_entities
            )
        else:
            caption = app.get_caption_name(chat_id, message.media_group_id)

        if not file_name and message.photo:
            file_name = f"{message.photo.file_unique_id}"

        gen_file_name = (
            app.get_file_name(message.id, file_name, caption) + file_name_suffix
        )

        file_save_path = app.get_file_save_path(_type, dirname, datetime_dir_name)

        temp_file_name = os.path.join(app.temp_save_path, dirname, gen_file_name)

        file_name = os.path.join(file_save_path, gen_file_name)
    return truncate_filename(file_name), truncate_filename(temp_file_name), file_format


_FAILED_RETRY_CACHE: Dict[Tuple[str, int], Tuple[pyrogram.types.Message, TaskNode]] = {}
MAX_FAILED_RETRY_CACHE = 500
_ACTIVE_CLIENT: Optional[pyrogram.Client] = None
_CLIENT_AUTH_ERROR: str = ""
_RUNTIME_STATE: dict = {
    "client": None,
    "client_started": False,
    "bot_started": False,
    "tasks": [],
}
_WEB_TASK_SEQ = 10000


def _resolve_chat_target(raw_target: str):
    cleaned = (raw_target or "").strip()
    if cleaned.startswith("@"):
        return cleaned[1:]
    try:
        return int(cleaned)
    except ValueError:
        return cleaned


async def _dispatch_web_create_task(payload: dict) -> Tuple[bool, str, dict]:
    global _WEB_TASK_SEQ
    client = _ACTIVE_CLIENT
    if client is None or not app.is_running:
        return (
            False,
            "Telegram 客户端未连接，无法下发下载任务",
            {},
        )

    mode = str(payload.get("mode") or "links").strip().lower()
    if mode == "links":
        raw_links = payload.get("links") or []
        if isinstance(raw_links, str):
            raw_links = [line.strip() for line in raw_links.splitlines() if line.strip()]
        links = [str(item).strip() for item in raw_links if str(item).strip()]
        if not links:
            return False, "请至少输入一条 Telegram 消息链接", {}

        queued_total = 0
        errors: List[str] = []
        seen_groups: set = set()
        for link_str in links:
            try:
                chat_id, post_id, topic_id = await parse_link(client, link_str)
                if not chat_id or not post_id:
                    errors.append(f"无法解析链接：{link_str}")
                    continue
                msg = await client.get_messages(chat_id, int(post_id))
                if not msg or getattr(msg, "empty", False):
                    errors.append(f"消息不存在或无权访问：{link_str}")
                    continue
                _WEB_TASK_SEQ += 1
                node = TaskNode(chat_id=chat_id, task_id=_WEB_TASK_SEQ, topic_id=topic_id)
                node.is_running = True
                if getattr(msg, "media_group_id", None):
                    gkey = (str(chat_id), str(msg.media_group_id))
                    if gkey in seen_groups:
                        continue
                    seen_groups.add(gkey)
                    group_msgs = await client.get_media_group(chat_id, int(post_id))
                    for gm in group_msgs:
                        if await add_download_task(gm, node):
                            queued_total += 1
                else:
                    if await add_download_task(msg, node):
                        queued_total += 1
            except Exception as exc:
                errors.append(f"{link_str}: {exc}")

        if queued_total == 0:
            return False, "; ".join(errors) if errors else "未找到可下载的媒体消息", {}
        msg_text = f"已入队 {queued_total} 个媒体下载任务"
        if errors:
            msg_text += f"（{len(errors)} 条链接解析失败）"
        return True, msg_text, {"queued": queued_total, "errors": errors}

    # Range / channel scan mode
    target = str(payload.get("target") or payload.get("chat_id") or "").strip()
    if not target:
        return False, "请填写频道链接、@用户名或 Chat ID", {}

    topic_id = None
    if target.startswith("http://") or target.startswith("https://"):
        chat_id, post_id, topic_id = await parse_link(client, target)
        if not chat_id:
            return False, f"无法解析频道链接：{target}", {}
    else:
        chat_id = _resolve_chat_target(target)
        post_id = 0

    subscribed_cfg = None
    with app._config_lock:
        for cfg_key, cfg_val in app.chat_download_config.items():
            if cfg_key == chat_id or str(cfg_key).lstrip("@") == str(chat_id).lstrip("@"):
                chat_id = cfg_key
                subscribed_cfg = cfg_val
                break

    start_id = int(payload.get("start_id") or 0)
    if start_id <= 0 and post_id:
        start_id = int(post_id)
    end_id = int(payload.get("end_id") or 0)
    limit = int(payload.get("limit") or 0)
    download_filter = str(payload.get("download_filter") or "").strip() or (
        subscribed_cfg.download_filter if subscribed_cfg else None
    )

    _WEB_TASK_SEQ += 1
    node = TaskNode(
        chat_id=chat_id,
        task_id=_WEB_TASK_SEQ,
        limit=limit,
        start_offset_id=start_id,
        end_offset_id=end_id,
        topic_id=topic_id,
        download_filter=download_filter,
    )
    chat_cfg = ChatDownloadConfig()
    if start_id > 0:
        chat_cfg.last_read_message_id = max(0, start_id - 1)
    elif subscribed_cfg is not None:
        chat_cfg.last_read_message_id = max(0, int(subscribed_cfg.last_read_message_id or 0))
    else:
        chat_cfg.last_read_message_id = 0
    chat_cfg.download_filter = download_filter
    if subscribed_cfg is not None:
        chat_cfg.upload_telegram_chat_id = subscribed_cfg.upload_telegram_chat_id

    async def _run_and_notify():
        try:
            await download_chat_task(client, chat_cfg, node)
            summary = f"频道 {chat_id} 扫描完成（起始 ID: {start_id or '最新'}，结束 ID: {end_id or '末尾'}）：新增入队 {node.total_task} 个任务"
            logger.info(summary)
            web_log.append_log("INFO", summary, "media_downloader:sync_channel")
            if node.total_task == 0:
                notifier.send_notification_async(
                    "频道扫描完成",
                    f"频道 {chat_id} 扫描完成，无新增可下载媒体",
                    event="download_complete",
                )
        except Exception as exc:
            err_msg = f"频道 {chat_id} 扫描失败：{exc}"
            logger.warning(err_msg)
            web_log.append_log("WARNING", err_msg, "media_downloader:sync_channel")

    app.loop.create_task(_run_and_notify())
    return (
        True,
        f"已启动频道 {chat_id} 扫描下载任务（起始 ID: {start_id or '最新'}，结束 ID: {end_id or '末尾'}）",
        {"task_id": _WEB_TASK_SEQ, "chat_id": str(chat_id)},
    )


def _handle_web_create_task(payload: dict) -> Tuple[bool, str, dict]:
    if _CLIENT_AUTH_ERROR:
        return (
            False,
            "Telegram 会话已失效（请稍后重新登录 Telegram 会话后再下发下载任务）",
            {},
        )
    if _ACTIVE_CLIENT is None or not app.is_running:
        return (
            False,
            "当前未连接 Telegram 客户端，请运行 python media_downloader.py 后再下发任务",
            {},
        )
    try:
        future = asyncio.run_coroutine_threadsafe(
            _dispatch_web_create_task(payload),
            app.loop,
        )
        return future.result(timeout=20)
    except Exception as exc:
        logger.warning("Web create task failed: %s", exc)
        return False, f"下发下载任务失败: {exc}", {}


register_create_task_handler(_handle_web_create_task)


def _remember_failed_task(message: pyrogram.types.Message, node: TaskNode) -> None:
    key = (str(node.chat_id), int(message.id))
    _FAILED_RETRY_CACHE[key] = (message, node)
    while len(_FAILED_RETRY_CACHE) > MAX_FAILED_RETRY_CACHE:
        _FAILED_RETRY_CACHE.pop(next(iter(_FAILED_RETRY_CACHE)))


def _handle_web_retry_task(chat_id: str, message_id: int) -> Tuple[bool, str]:
    """Requeue a failed download requested from the Web UI."""
    key = (str(chat_id), int(message_id))
    cached = _FAILED_RETRY_CACHE.pop(key, None)
    if cached and app.is_running:
        message, node = cached
        clear_download_cancelled(node.chat_id, message.id)
        node.failed_download_retry_count[message.id] = 0
        node.queued_message_ids.discard(message.id)
        try:
            future = asyncio.run_coroutine_threadsafe(
                add_download_task(message, node, is_retry=True),
                app.loop,
            )
            queued = future.result(timeout=5)
            if queued:
                return True, f"已重新入队 Message[{message.id}]"
        except Exception as exc:
            logger.warning("Web retry scheduling failed for %s: %s", key, exc)

    # Fallback: record into chat_download_config.ids_to_retry for next scan.
    for cfg_chat_id, chat_cfg in app.chat_download_config.items():
        if str(cfg_chat_id) == key[0]:
            if key[1] not in chat_cfg.ids_to_retry:
                chat_cfg.ids_to_retry.append(key[1])
            return True, f"已加入待重试列表 Message[{key[1]}]"
    return False, f"未找到可重试的任务上下文 Message[{key[1]}]"


register_retry_handler(_handle_web_retry_task)


async def add_download_task(
    message: pyrogram.types.Message,
    node: TaskNode,
    is_retry: bool = False,
):
    """Add Download task"""
    if message.empty:
        return False
    if not is_retry:
        clear_download_cancelled(node.chat_id, message.id)
    elif is_download_cancelled(node.chat_id, message.id):
        return False
    if message.id in node.queued_message_ids:
        logger.warning(
            "Message[{}]: already queued for chat {}, ignoring duplicate task.",
            message.id,
            node.chat_id,
        )
        return False
    node.queued_message_ids.add(message.id)
    node.download_result_detail.pop(message.id, None)
    node.download_status[message.id] = DownloadStatus.Downloading
    _, display_name, expected_size = _get_message_log_meta(message)
    retry_count = node.failed_download_retry_count.get(message.id, 0)
    set_download_task_status(
        node.chat_id,
        message.id,
        node,
        "retrying" if is_retry else "queued",
        file_name=display_name,
        total_size=expected_size,
        attempt=retry_count + 1,
        retry_count=retry_count,
        chat_title=_get_chat_display_name(node.chat_id, message),
        is_active=True,
    )
    await queue.put((message, node))
    if not is_retry:
        node.total_task += 1
    _log_download_task_event("Queued", message, node)
    return True


async def save_msg_to_file(
    app, chat_id: Union[int, str], message: pyrogram.types.Message
):
    """Write message text into file"""
    dirname = _get_message_dirname(chat_id, message)
    datetime_dir_name = message.date.strftime(app.date_format) if message.date else "0"

    file_save_path = app.get_file_save_path("msg", dirname, datetime_dir_name)
    file_name = os.path.join(
        file_save_path,
        f"{app.get_file_name(message.id, None, None)}.txt",
    )

    os.makedirs(os.path.dirname(file_name), exist_ok=True)

    if _is_exist(file_name):
        return DownloadStatus.SkipDownload, None

    with open(file_name, "w", encoding="utf-8") as f:
        f.write(message.text or "")

    return DownloadStatus.SuccessDownload, file_name


async def download_task(
    client: pyrogram.Client, message: pyrogram.types.Message, node: TaskNode
):
    """Download media and return its final local status."""

    download_status, file_name = await download_media(
        client, message, app.media_types, app.file_formats, node
    )

    if app.enable_download_txt and message.text and not message.media:
        download_status, file_name = await save_msg_to_file(app, node.chat_id, message)

    try:
        file_size = os.path.getsize(file_name) if file_name else 0
    except FileNotFoundError:
        file_size = 0

    return download_status, file_name, file_size


def _extract_message_media_identity(
    message: pyrogram.types.Message,
) -> Tuple[str, str]:
    """Return ``(media_type, file_unique_id)`` safely (ignoring non-str mocks)."""
    for mtype in (
        "audio",
        "video",
        "document",
        "photo",
        "voice",
        "video_note",
        "animation",
    ):
        media_obj = getattr(message, mtype, None)
        if media_obj is None:
            continue
        uid = getattr(media_obj, "file_unique_id", None)
        if isinstance(uid, str) and uid.strip():
            return mtype, uid.strip()
        return mtype, ""
    return "", ""


async def finalize_download_task(
    client: pyrogram.Client,
    message: pyrogram.types.Message,
    node: TaskNode,
    download_status: DownloadStatus,
    file_name: Optional[str],
    file_size: int = 0,
    elapsed_seconds: float = 0,
):
    """Persist task state and run post-download hooks."""

    result_detail = node.download_result_detail.pop(message.id, None)
    status_name = {
        DownloadStatus.SuccessDownload: "success",
        DownloadStatus.FailedDownload: "failed",
        DownloadStatus.SkipDownload: "skipped",
    }.get(download_status, "failed")
    _, display_name, expected_size = _get_message_log_meta(message)
    result_file_name = file_name or display_name
    retry_count = node.failed_download_retry_count.get(message.id, 0)
    node.download_history[message.id] = {
        "status": status_name,
        "file_name": _get_display_file_name(message, result_file_name),
        "reason": result_detail or "",
        "attempt": retry_count + 1,
        "retry_count": retry_count,
    }
    while len(node.download_history) > 100:
        node.download_history.pop(next(iter(node.download_history)))
    if not node.bot:
        app.set_download_id(node, message.id, download_status)
    node.download_status[message.id] = download_status
    if download_status is DownloadStatus.FailedDownload:
        _remember_failed_task(message, node)
    chat_display_name = _get_chat_display_name(node.chat_id, message)
    finish_download_status(
        node.chat_id,
        message.id,
        download_status is DownloadStatus.SuccessDownload,
        state=status_name,
        reason=result_detail or "",
        file_name=result_file_name,
        total_size=file_size or expected_size,
        node=node,
        attempt=retry_count + 1,
        retry_count=retry_count,
        chat_title=chat_display_name,
    )
    media_type_name, media_unique_id = _extract_message_media_identity(message)
    persisted_status = (
        "duplicate"
        if status_name == "skipped" and (result_detail or "").startswith("全局去重跳过")
        else status_name
    )
    history_store.record_download(
        chat_id=node.chat_id,
        chat_title=chat_display_name,
        message_id=message.id,
        filename=result_file_name,
        save_path=file_name or "",
        media_type=media_type_name,
        file_size=file_size or expected_size,
        file_unique_id=media_unique_id,
        status=persisted_status,
        reason=result_detail or "",
        attempt=retry_count + 1,
        retry_count=retry_count,
    )

    try:
        await upload_telegram_chat(
            client,
            node.upload_user if node.upload_user else client,
            app,
            node,
            message,
            download_status,
            file_name,
        )

        # rclone upload
        if (
            not node.upload_telegram_chat_id
            and download_status is DownloadStatus.SuccessDownload
            and file_name
        ):
            ui_file_name = file_name
            if app.hide_file_name:
                ui_file_name = f"****{os.path.splitext(file_name)[-1]}"
            if await app.upload_file(
                file_name, update_cloud_upload_stat, (node, message.id, ui_file_name)
            ):
                node.upload_success_count += 1
    except Exception as e:
        logger.exception(f"Message[{message.id}]: post-download hook failed: {e}")

    if (
        download_status is DownloadStatus.SuccessDownload
        and file_name
        and os.path.isfile(file_name)
    ):
        message_caption = (
            getattr(message, "caption", None) or getattr(message, "text", None) or ""
        )
        if app.archive_config.enable and archive.is_archive_file(file_name):
            try:
                await app.loop.run_in_executor(
                    app.executor,
                    lambda: archive.extract_archive(
                        file_name,
                        chat_title=chat_display_name,
                        caption=str(message_caption),
                        config=app.archive_config,
                    ),
                )
            except Exception as exc:
                logger.warning(
                    "Message[{}]: archive extraction failed: {}", message.id, exc
                )
        elif app.organize_config.enable:
            organizer.enqueue_downloaded_file(
                file_name,
                chat_display_name,
                caption=str(message_caption),
            )

    await report_bot_download_status(
        node.bot,
        node,
        download_status,
        file_size,
    )
    _log_download_task_event(
        "Finished",
        message,
        node,
        file_name=file_name,
        file_size=file_size,
        download_status=download_status,
        elapsed_seconds=elapsed_seconds,
        detail=result_detail,
    )
    if (
        download_status is DownloadStatus.FailedDownload
        and not is_download_cancelled(node.chat_id, message.id)
        and (result_detail or "") != "用户手动取消"
    ):
        notifier.send_notification_async(
            "媒体下载失败",
            f"频道 {chat_display_name} · Message[{message.id}] "
            f"({_get_display_file_name(message, result_file_name)})：{result_detail or 'download failed'}",
            event="download_failed",
            level="warning",
            cooldown_key=f"download_failed:{node.chat_id}",
        )

    if not node.is_collecting_tasks and node.total_task > 0:
        finished_statuses = [
            st for st in node.download_status.values() if st is not DownloadStatus.Downloading
        ]
        if len(finished_statuses) >= node.total_task and not getattr(
            node, "_download_complete_notified", False
        ):
            node._download_complete_notified = True
            ok_cnt = sum(1 for st in finished_statuses if st is DownloadStatus.SuccessDownload)
            skip_cnt = sum(1 for st in finished_statuses if st is DownloadStatus.SkipDownload)
            fail_cnt = sum(1 for st in finished_statuses if st is DownloadStatus.FailedDownload)
            if ok_cnt > 0 or fail_cnt > 0:
                notifier.send_notification_async(
                    "频道下载任务完成",
                    f"频道 {chat_display_name}：成功 {ok_cnt} · 跳过 {skip_cnt} · 失败 {fail_cnt}",
                    event="download_complete",
                    level="info" if fail_cnt == 0 else "warning",
                )

    if node.chat_id in app.chat_download_config:
        # Only flag the checkpoint as dirty; the main loop flushes it
        # periodically so each finished file does not block the event loop
        # on synchronous YAML writes.
        app.mark_config_dirty()
    node.failed_download_retry_count.pop(message.id, None)
    node.queued_message_ids.discard(message.id)
    clear_download_cancelled(node.chat_id, message.id)


def _should_retry_failed_download(
    node: TaskNode,
    message_id: int,
    download_status: DownloadStatus,
) -> bool:
    """Whether a failed task should be retried again in this run."""

    if download_status is not DownloadStatus.FailedDownload:
        return False

    if node.is_stop_transmission or is_download_cancelled(node.chat_id, message_id):
        return False

    if app.failed_download_retry_count <= 0:
        return False

    current_retry = node.failed_download_retry_count.get(message_id, 0)
    return current_retry < app.failed_download_retry_count


def _increment_finished_task(node: TaskNode):
    """Count one task as terminal without assuming it is a configured chat."""
    if node.chat_id in app.chat_download_config:
        app.chat_download_config[node.chat_id].finish_task += 1


def _finish_abandoned_retry(message: pyrogram.types.Message, node: TaskNode, reason: str):
    """Finalize a retry which can no longer be put back on the queue."""
    node.download_result_detail[message.id] = reason
    node.download_status[message.id] = DownloadStatus.FailedDownload
    _remember_failed_task(message, node)
    finish_download_status(
        node.chat_id,
        message.id,
        False,
        state="failed",
        reason=reason,
        node=node,
        retry_count=node.failed_download_retry_count.get(message.id, 0),
        chat_title=_get_chat_display_name(node.chat_id, message),
    )
    _increment_finished_task(node)
    node.failed_download_retry_count.pop(message.id, None)
    node.queued_message_ids.discard(message.id)


async def _retry_failed_download_later(
    message: pyrogram.types.Message,
    node: TaskNode,
    retry_index: int,
):
    """Requeue a failed task after a short cooldown."""

    wait_seconds = max(app.failed_download_retry_interval, 0)
    logger.warning(
        f"Message[{message.id}]: download failed, scheduling retry "
        f"{retry_index}/{app.failed_download_retry_count} in {wait_seconds} seconds."
    )
    try:
        await asyncio.sleep(wait_seconds)
    except asyncio.CancelledError:
        _finish_abandoned_retry(message, node, "retry cancelled")
        raise

    if node.is_stop_transmission or is_download_cancelled(node.chat_id, message.id):
        _finish_abandoned_retry(
            message,
            node,
            "用户手动取消"
            if is_download_cancelled(node.chat_id, message.id)
            else "task stopped before retry",
        )
        clear_download_cancelled(node.chat_id, message.id)
        return

    if app.is_running:
        queued = await add_download_task(message, node, is_retry=True)
        if not queued:
            _finish_abandoned_retry(message, node, "retry task could not be queued")
    else:
        _finish_abandoned_retry(message, node, "app stopped before retry")


def _schedule_failed_download_retry(
    message: pyrogram.types.Message,
    node: TaskNode,
    download_status: DownloadStatus,
) -> bool:
    """Schedule a same-run retry for a failed download."""

    if not _should_retry_failed_download(node, message.id, download_status):
        return False

    retry_index = node.failed_download_retry_count.get(message.id, 0) + 1
    node.failed_download_retry_count[message.id] = retry_index
    node.queued_message_ids.discard(message.id)
    mark_download_retrying(
        node.chat_id,
        message.id,
        node,
        retry_index,
        node.download_result_detail.get(message.id, "download failed"),
        chat_title=_get_chat_display_name(node.chat_id, message),
    )
    app.loop.create_task(_retry_failed_download_later(message, node, retry_index))
    return True


# pylint: disable = R0915,R0914


@record_download_status
async def download_media(
    client: pyrogram.client.Client,
    message: pyrogram.types.Message,
    media_types: List[str],
    file_formats: dict,
    node: TaskNode,
):
    """
    Download media from Telegram.

    Each media transfer is attempted up to three times with
    exponential backoff. A task that still fails can be requeued
    according to the failed-download retry settings.

    Parameters
    ----------
    client: pyrogram.client.Client
        Client to interact with Telegram APIs.
    message: pyrogram.types.Message
        Message object retrieved from telegram.
    media_types: list
        List of strings of media types to be downloaded.
        Ex : `["audio", "photo"]`
        Supported formats:
            * audio
            * document
            * photo
            * video
            * voice
    file_formats: dict
        Dictionary containing the list of file_formats
        to be downloaded for `audio`, `document` & `video`
        media types.

    Returns
    -------
    int
        Current message id.
    """

    # pylint: disable = R0912

    file_name: str = ""
    ui_file_name: str = ""
    task_start_time: float = time.time()
    media_size = 0
    _media = None
    original_message_id = message.id
    try:
        message = await _fetch_message_with_retry(client, message)
    except Exception as error:
        node.download_result_detail[original_message_id] = _format_exception_reason(error)
        logger.error(
            "Message[{}]: could not refresh before download: {}",
            original_message_id,
            _format_exception_reason(error),
        )
        return DownloadStatus.FailedDownload, None

    node.download_result_detail.pop(message.id, None)
    chat_title = _get_chat_display_name(node.chat_id, message)
    try:
        for _type in media_types:
            _media = getattr(message, _type, None)
            if _media is None:
                continue
            file_name, temp_file_name, file_format = await _get_media_meta(
                node.chat_id, message, _media, _type
            )
            media_size = getattr(_media, "file_size", 0)

            ui_file_name = file_name
            if app.hide_file_name:
                ui_file_name = f"****{os.path.splitext(file_name)[-1]}"

            if _can_download(_type, file_formats, file_format):
                media_uid = getattr(_media, "file_unique_id", None)
                if (
                    getattr(app, "enable_global_dedup", True)
                    and isinstance(media_uid, str)
                    and media_uid.strip()
                ):
                    dup = history_store.find_duplicate_by_unique_id(media_uid.strip())
                    if dup:
                        origin = dup.get("chat_title") or dup.get("chat_id") or "历史记录"
                        node.download_result_detail[message.id] = (
                            f"全局去重跳过（已在 {origin} 下载过：{dup.get('filename', '')}）"
                        )
                        logger.info(
                            f"id={message.id} {ui_file_name} skipped by global dedup "
                            f"(file_unique_id={media_uid.strip()}, origin={origin})."
                        )
                        return DownloadStatus.SkipDownload, None

                if _is_exist(file_name):
                    file_size = os.path.getsize(file_name)
                    # Without a reported media size any existing file is
                    # treated as complete; partial transfers never reach the
                    # final path (they stay in the temp directory).
                    if not media_size or file_size == media_size:
                        node.download_result_detail[message.id] = "already exists"
                        logger.info(
                            f"id={message.id} {ui_file_name} "
                            f"{_t('already download,download skipped')}.\n"
                        )

                        return DownloadStatus.SkipDownload, None
            else:
                node.download_result_detail[message.id] = "filtered by file_formats"
                return DownloadStatus.SkipDownload, None

            break
    except Exception as e:
        node.download_result_detail[message.id] = _format_exception_reason(e)
        logger.error(
            f"Message[{message.id}]: "
            f"{_t('could not be downloaded due to following exception')}:\n[{e}].",
            exc_info=True,
        )
        return DownloadStatus.FailedDownload, None
    if _media is None:
        node.download_result_detail[message.id] = "no matched media"
        return DownloadStatus.SkipDownload, None

    failure_reason = "download failed"
    message_id = message.id

    for retry in range(MAX_DOWNLOAD_ATTEMPTS):
        if node.is_stop_transmission or is_download_cancelled(node.chat_id, message_id):
            failure_reason = (
                "用户手动取消"
                if is_download_cancelled(node.chat_id, message_id)
                else "任务已停止"
            )
            _cleanup_temp_download(temp_file_name)
            break
        try:
            temp_download_path = await _download_media_with_timeout(
                client,
                message,
                temp_file_name,
                message_id,
                ui_file_name,
                task_start_time,
                node,
                chat_title,
            )

            if node.is_stop_transmission or is_download_cancelled(node.chat_id, message_id):
                failure_reason = (
                    "用户手动取消"
                    if is_download_cancelled(node.chat_id, message_id)
                    else "任务已停止"
                )
                _cleanup_temp_download(temp_file_name)
                break

            if temp_download_path and isinstance(temp_download_path, str):
                _check_download_finish(media_size, temp_download_path, ui_file_name)
                await asyncio.sleep(0.5)
                _move_to_download_path(temp_download_path, file_name)
                # TODO: if not exist file size or media
                node.download_result_detail.pop(message.id, None)
                return DownloadStatus.SuccessDownload, file_name
            failure_reason = "download did not return a file path"
            if _check_timeout(retry, message.id):
                logger.error(
                    "Message[{}]: download returned no file path after {} attempts.",
                    message.id,
                    MAX_DOWNLOAD_ATTEMPTS,
                )
                break
            wait_seconds = _retry_delay(retry)
            logger.warning(
                "Message[{}]: download returned no file path, retrying in {} seconds.",
                message.id,
                wait_seconds,
            )
            await asyncio.sleep(wait_seconds)
        except DownloadSizeMismatch:
            failure_reason = "downloaded file size mismatch"
            logger.warning(
                f"Message[{message.id}]: downloaded file size mismatch, retrying..."
            )
            if _check_timeout(retry, message.id):
                logger.error(
                    f"Message[{message.id}]: size mismatch after "
                    f"{MAX_DOWNLOAD_ATTEMPTS} attempts, download skipped."
                )
                break
            await asyncio.sleep(_retry_delay(retry))
        except pyrogram.errors.exceptions.bad_request_400.BadRequest:
            failure_reason = "file reference expired"
            _cleanup_temp_download(temp_file_name)
            logger.warning(
                f"Message[{message.id}]: {_t('file reference expired, refetching')}..."
            )
            if _check_timeout(retry, message.id):
                # pylint: disable = C0301
                logger.error(
                    f"Message[{message.id}]: "
                    f"{_t('file reference expired for 3 retries, download skipped.')}"
                )
                break
            await asyncio.sleep(_retry_delay(retry))
            try:
                message = await _fetch_message_with_retry(client, message)
            except Exception as error:
                failure_reason = _format_exception_reason(error)
                logger.error(
                    "Message[{}]: could not refresh expired file reference: {}",
                    message.id,
                    failure_reason,
                )
                break
        except pyrogram.errors.exceptions.flood_420.FloodWait as wait_err:
            failure_reason = f"FloodWait: {wait_err.value}s"
            _cleanup_temp_download(temp_file_name)
            logger.warning("Message[{}]: FloodWait {}", message.id, wait_err.value)
            if _check_timeout(retry, message.id):
                break
            await asyncio.sleep(max(wait_err.value, 0))
        except (TimeoutError, asyncio.TimeoutError, TypeError, ConnectionError, OSError) as e:
            failure_reason = _format_exception_reason(e)
            _cleanup_temp_download(temp_file_name)
            if _check_timeout(retry, message.id):
                logger.error(
                    f"Message[{message.id}]: {_t('Timing out after 3 reties, download skipped.')}"
                )
                break
            wait_seconds = _retry_delay(retry)
            # pylint: disable = C0301
            logger.warning(
                f"{_t('Timeout Error occurred when downloading Message')}[{message.id}], "
                f"{_t('retrying after')} {wait_seconds} {_t('seconds')}"
            )
            await asyncio.sleep(wait_seconds)
        except (pyrogram.errors.Unauthorized, pyrogram.errors.Forbidden) as error:
            failure_reason = _format_exception_reason(error)
            _cleanup_temp_download(temp_file_name)
            logger.error(
                "Message[{}]: download is not authorized: {}",
                message.id,
                failure_reason,
            )
            break
        except Exception as e:
            failure_reason = _format_exception_reason(e)
            _cleanup_temp_download(temp_file_name)
            if _check_timeout(retry, message.id):
                # pylint: disable = C0301
                logger.exception(
                    f"Message[{message.id}]: "
                    f"{_t('could not be downloaded due to following exception')}:\n[{e}]."
                )
                break
            wait_seconds = _retry_delay(retry)
            logger.warning(
                "Message[{}]: download failed ({}), retrying in {} seconds.",
                message.id,
                failure_reason,
                wait_seconds,
            )
            await asyncio.sleep(wait_seconds)

    node.download_result_detail[message.id] = failure_reason
    return DownloadStatus.FailedDownload, None


def _load_config():
    """Load config"""
    app.load_config()


def _check_config() -> bool:
    """Check config"""
    print_meta(logger)
    try:
        _load_config()
        logger.add(
            os.path.join(app.log_file_path, "tdl.log"),
            rotation="10 MB",
            retention="10 days",
            level=app.log_level,
        )
    except Exception as e:
        logger.exception(f"load config error: {e}")
        return False

    return True


async def worker(client: pyrogram.client.Client):
    """Work for download task"""
    while app.is_running:
        message = None
        node = None
        started_at = None
        try:
            item = await queue.get()
            message = item[0]
            node: TaskNode = item[1]

            if node.is_stop_transmission:
                if node.chat_id in app.chat_download_config:
                    app.chat_download_config[node.chat_id].finish_task += 1
                node.queued_message_ids.discard(message.id)
                continue

            if is_download_cancelled(node.chat_id, message.id):
                node.download_result_detail[message.id] = "用户手动取消"
                await finalize_download_task(
                    client,
                    message,
                    node,
                    DownloadStatus.FailedDownload,
                    None,
                    0,
                    0,
                )
                continue

            _log_download_task_event("Starting", message, node)
            started_at = time.time()
            download_status = DownloadStatus.FailedDownload
            file_name = None
            file_size = 0
            if node.client:
                download_status, file_name, file_size = await download_task(
                    node.client, message, node
                )
            else:
                download_status, file_name, file_size = await download_task(
                    client, message, node
                )

            if download_status is DownloadStatus.Downloading:
                logger.info(
                    "Message[{}]: already downloading, skipping duplicate queue entry.",
                    message.id,
                )
                if node.chat_id in app.chat_download_config:
                    app.chat_download_config[node.chat_id].finish_task += 1
                node.queued_message_ids.discard(message.id)
                continue

            if _schedule_failed_download_retry(message, node, download_status):
                continue

            await finalize_download_task(
                client,
                message,
                node,
                download_status,
                file_name,
                file_size,
                time.time() - started_at,
            )
        except Exception as e:
            logger.exception(f"{e}")
            if node and message:
                try:
                    if _schedule_failed_download_retry(
                        message, node, DownloadStatus.FailedDownload
                    ):
                        continue
                    node.download_result_detail[message.id] = _format_exception_reason(e)
                    node.download_status[message.id] = DownloadStatus.FailedDownload
                    await finalize_download_task(
                        client,
                        message,
                        node,
                        DownloadStatus.FailedDownload,
                        None,
                        0,
                        time.time() - started_at if started_at else 0,
                    )
                except Exception as finalize_error:
                    logger.exception(
                        "Message[{}]: failed to finalize broken task: {}",
                        message.id,
                        _format_exception_reason(finalize_error),
                    )
                    # Land the counters even when finalize fails so task
                    # accounting cannot hang waiting for a missing finish.
                    if node.chat_id in app.chat_download_config:
                        app.chat_download_config[node.chat_id].finish_task += 1
                    node.download_status[message.id] = DownloadStatus.FailedDownload
                    node.queued_message_ids.discard(message.id)


async def download_chat_task(
    client: pyrogram.Client,
    chat_download_config: ChatDownloadConfig,
    node: TaskNode,
):
    """Download all task"""
    node.is_running = True
    node.is_collecting_tasks = True
    chat_download_config.node = node

    try:
        messages_iter = get_chat_history_v2(
            client,
            node.chat_id,
            limit=node.limit,
            max_id=node.end_offset_id,
            offset_id=chat_download_config.last_read_message_id,
            reverse=True,
        )

        if chat_download_config.ids_to_retry:
            logger.info(f"{_t('Downloading files failed during last run')}...")
            skipped_messages: list = await client.get_messages(  # type: ignore
                chat_id=node.chat_id, message_ids=chat_download_config.ids_to_retry
            )

            for message in skipped_messages:
                if message is None or message.empty:
                    continue
                await add_download_task(message, node)

        async for message in messages_iter:  # type: ignore
            meta_data = MetaData()

            caption = message.caption
            if caption:
                caption = validate_title(caption)
                app.set_caption_name(node.chat_id, message.media_group_id, caption)
                app.set_caption_entities(
                    node.chat_id, message.media_group_id, message.caption_entities
                )
            else:
                caption = app.get_caption_name(node.chat_id, message.media_group_id)
            set_meta_data(meta_data, message, caption)

            if app.need_skip_message(chat_download_config, message.id):
                continue

            if app.exec_filter(chat_download_config, meta_data):
                await add_download_task(message, node)
            else:
                node.download_status[message.id] = DownloadStatus.SkipDownload
                if message.media_group_id:
                    await upload_telegram_chat(
                        client,
                        node.upload_user,
                        app,
                        node,
                        message,
                        DownloadStatus.SkipDownload,
                    )
    finally:
        chat_download_config.need_check = True
        chat_download_config.total_task = node.total_task
        node.is_collecting_tasks = False


_auto_sync_state: dict = {
    "running": False,
    "last_run_at": 0.0,
    "last_queued": 0,
    "last_channels": 0,
    "last_message": "",
}
_auto_sync_lock = asyncio.Lock()


def get_auto_sync_status() -> dict:
    """Return a snapshot of the periodic channel auto-sync scheduler."""
    last_run = float(_auto_sync_state.get("last_run_at") or 0.0)
    interval_sec = max(5, int(getattr(app, "auto_sync_interval_minutes", 60) or 60)) * 60
    next_run = (last_run + interval_sec) if (app.auto_sync_enable and last_run > 0) else 0.0
    return {
        **dict(_auto_sync_state),
        "enabled": bool(app.auto_sync_enable),
        "interval_minutes": int(app.auto_sync_interval_minutes),
        "next_run_at": next_run,
    }


register_auto_sync_status_provider(get_auto_sync_status)


async def _sync_all_subscribed_channels(
    client: pyrogram.Client, *, only_auto_sync_enabled: bool = True
) -> Tuple[bool, str, dict]:
    """Run one incremental sync cycle across subscribed channels."""
    global _WEB_TASK_SEQ
    if _auto_sync_lock.locked():
        return False, "已有频道同步任务正在运行中，请稍候", get_auto_sync_status()

    async with _auto_sync_lock:
        _auto_sync_state["running"] = True
        synced_channels = 0
        queued_total = 0
        errors: List[str] = []
        try:
            with app._config_lock:
                items = list(app.chat_download_config.items())

            for key, cfg in items:
                if only_auto_sync_enabled and not getattr(cfg, "auto_sync", True):
                    logger.info("Auto-sync skipped channel {}: auto_sync disabled", key)
                    continue
                if getattr(cfg.node, "is_collecting_tasks", False):
                    logger.info("Auto-sync skipped channel {}: already collecting tasks", key)
                    web_log.append_log(
                        "INFO",
                        f"频道 {key} 正在扫描中，本次跳过",
                        "media_downloader:sync_all_channels",
                    )
                    continue
                _WEB_TASK_SEQ += 1
                node = TaskNode(
                    chat_id=key,
                    task_id=_WEB_TASK_SEQ,
                    download_filter=cfg.download_filter,
                )
                scan_cfg = ChatDownloadConfig()
                scan_cfg.last_read_message_id = max(0, int(cfg.last_read_message_id or 0))
                scan_cfg.download_filter = cfg.download_filter
                scan_cfg.upload_telegram_chat_id = cfg.upload_telegram_chat_id
                try:
                    await download_chat_task(client, scan_cfg, node)
                    synced_channels += 1
                    queued_total += node.total_task
                except Exception as exc:
                    errors.append(f"{key}: {exc}")
                    logger.warning("Auto-sync channel {} error: {}", key, exc)

            msg = f"同步 {synced_channels} 个频道完成，新增入队 {queued_total} 个任务"
            if errors:
                msg += f"（失败 {len(errors)} 个）"
            logger.info("Channel sync result: {}", msg)
            web_log.append_log(
                "WARNING" if errors else "INFO",
                msg,
                "media_downloader:sync_all_channels",
            )
            _auto_sync_state.update(
                {
                    "last_run_at": time.time(),
                    "last_queued": queued_total,
                    "last_channels": synced_channels,
                    "last_message": msg,
                }
            )
            return len(errors) == 0, msg, get_auto_sync_status()
        finally:
            _auto_sync_state["running"] = False


async def _channel_auto_sync_loop(client: pyrogram.Client):
    """Background coroutine that periodically scans subscribed channels for new media."""
    _auto_sync_state["last_run_at"] = time.time()
    while app.is_running:
        await asyncio.sleep(30)
        if not app.is_running or not app.auto_sync_enable:
            continue
        if get_download_state() is DownloadState.StopDownload:
            continue
        interval_sec = max(5, int(app.auto_sync_interval_minutes or 60)) * 60
        if time.time() - float(_auto_sync_state.get("last_run_at") or 0.0) < interval_sec:
            continue
        try:
            ok, msg, _ = await _sync_all_subscribed_channels(
                client, only_auto_sync_enabled=True
            )
            logger.info("Periodic channel auto-sync (ok={}): {}", ok, msg)
        except Exception as exc:
            logger.warning("Periodic channel auto-sync failed: {}", exc)


def _handle_web_sync_all_channels() -> Tuple[bool, str, dict]:
    if _CLIENT_AUTH_ERROR:
        return (
            False,
            "Telegram 会话已失效（请稍后重新登录 Telegram 会话后再同步频道）",
            get_auto_sync_status(),
        )
    if _ACTIVE_CLIENT is None or not app.is_running:
        return (
            False,
            "当前未连接 Telegram 客户端，请运行 python media_downloader.py 后再同步",
            get_auto_sync_status(),
        )
    if _auto_sync_lock.locked():
        return False, "已有频道同步任务正在运行中，请稍候", get_auto_sync_status()

    async def _kickoff():
        try:
            await _sync_all_subscribed_channels(_ACTIVE_CLIENT, only_auto_sync_enabled=True)
        except Exception as exc:
            err_msg = f"一键同步全部频道异常：{exc}"
            logger.warning(err_msg)
            web_log.append_log("WARNING", err_msg, "media_downloader:sync_all_channels")

    app.loop.call_soon_threadsafe(app.loop.create_task, _kickoff())
    return True, "已触发全部自动追更频道的增量扫描", get_auto_sync_status()


register_sync_all_handler(_handle_web_sync_all_channels)


async def download_all_chat(client: pyrogram.Client):
    """Download All chat"""
    with app._config_lock:
        chat_items = list(app.chat_download_config.items())
    for key, value in chat_items:
        value.node = TaskNode(chat_id=key)
        try:
            await download_chat_task(client, value, value.node)
        except Exception as e:
            logger.warning(f"Download {key} error: {e}")
        finally:
            value.need_check = True
    _auto_sync_state["last_run_at"] = time.time()


async def run_until_all_task_finish():
    """Normal download"""
    max_wait = app.run_until_all_task_finish_timeout
    waited = 0
    while True:
        finish: bool = True
        with app._config_lock:
            chat_values = list(app.chat_download_config.values())
        for value in chat_values:
            if not value.need_check or value.total_task != value.finish_task:
                finish = False

        if (not app.bot_token and not app.auto_sync_enable and finish) or app.restart_program:
            break

        if (
            app.config_dirty
            and time.time() - app._last_config_flush >= app.config_flush_interval
        ):
            try:
                app.update_config()
            except Exception as error:
                logger.warning("periodic config flush failed: {}", error)

        if max_wait > 0 and waited >= max_wait:
            logger.warning("Timeout waiting for tasks to finish, forcing exit.")
            break

        await asyncio.sleep(1)
        waited += 1


def _exec_loop():
    """Exec loop"""

    app.loop.run_until_complete(run_until_all_task_finish())


async def start_server(client: pyrogram.Client):
    """
    Start the server using the provided client.
    """
    await client.start()


async def stop_server(client: pyrogram.Client):
    """
    Stop the server using the provided client.
    """
    await client.stop()


def _new_tg_client() -> HookClient:
    return HookClient(
        app.application_name,
        api_id=app.api_id,
        api_hash=app.api_hash,
        proxy=app.proxy,
        workdir=app.session_file_path,
        start_timeout=app.start_timeout,
        no_updates=True,
    )


async def _stop_tg_runtime() -> None:
    """Stop active Telegram client, bot, and background download tasks cleanly."""
    global _ACTIVE_CLIENT
    tasks = list(_RUNTIME_STATE.get("tasks") or [])
    _RUNTIME_STATE["tasks"] = []
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)

    if _RUNTIME_STATE.get("bot_started"):
        _RUNTIME_STATE["bot_started"] = False
        try:
            await stop_download_bot()
        except Exception as exc:
            logger.warning("stop_download_bot warning: {}", exc)

    client = _RUNTIME_STATE.get("client")
    was_started = bool(_RUNTIME_STATE.get("client_started"))
    _RUNTIME_STATE["client"] = None
    _RUNTIME_STATE["client_started"] = False
    _ACTIVE_CLIENT = None
    if was_started and client is not None:
        try:
            await stop_server(client)
        except ConnectionError:
            pass
        except Exception as exc:
            logger.warning("stop_server warning: {}", exc)


async def _start_tg_runtime():
    """Start Telegram client, download workers, auto-sync loop, and optional bot."""
    global _ACTIVE_CLIENT, _CLIENT_AUTH_ERROR
    client = _new_tg_client()
    set_max_concurrent_transmissions(client, app.max_concurrent_transmissions)
    _RUNTIME_STATE["client"] = client
    await start_server(client)
    _RUNTIME_STATE["client_started"] = True
    _ACTIVE_CLIENT = client
    _CLIENT_AUTH_ERROR = ""
    tg_auth.set_connected(getattr(client, "me", None))
    logger.success(_t("Successfully started (Press Ctrl+C to stop)"))

    tasks: List[asyncio.Task] = []
    tasks.append(app.loop.create_task(download_all_chat(client)))
    tasks.append(app.loop.create_task(_channel_auto_sync_loop(client)))
    for _ in range(app.max_download_task):
        tasks.append(app.loop.create_task(worker(client)))
    _RUNTIME_STATE["tasks"] = tasks

    if app.bot_token:
        try:
            await start_download_bot(app, client, add_download_task, download_chat_task)
            _RUNTIME_STATE["bot_started"] = True
        except Exception as exc:
            logger.warning("start_download_bot failed after client start: {}", exc)

    return getattr(client, "me", None)


async def _run_web_only_loop():
    """Keep Web UI, organizer, and MeTube bridge alive when Telegram auth is unavailable."""
    while app.is_running and not app.restart_program:
        if _ACTIVE_CLIENT is not None:
            # Telegram client was hot-started via Web UI re-login;
            # transition seamlessly to the standard runtime loop.
            await run_until_all_task_finish()
            return
        if (
            app.config_dirty
            and time.time() - app._last_config_flush >= app.config_flush_interval
        ):
            try:
                app.update_config()
            except Exception as error:
                logger.warning("periodic config flush failed: {}", error)
        await asyncio.sleep(1)


def main():
    """Main function of the downloader."""
    global _ACTIVE_CLIENT, _CLIENT_AUTH_ERROR
    _CLIENT_AUTH_ERROR = ""
    try:
        app.pre_run()
        tg_auth.configure(
            app,
            app.loop,
            before_replace=_stop_tg_runtime,
            after_replace=_start_tg_runtime,
        )
        init_web(app)

        try:
            app.loop.run_until_complete(_start_tg_runtime())
        except pyrogram.errors.Unauthorized as auth_err:
            _CLIENT_AUTH_ERROR = str(auth_err)
            tg_auth.set_auth_required(str(auth_err))
            logger.error(
                "Telegram 会话已失效（{}），已进入仅 Web/整理/MeTube 降级模式；"
                "可在 Web「系统设置 → Telegram 账号会话」中直接重新登录恢复下载。",
                auth_err,
            )
            web_log.append_log(
                "ERROR",
                f"Telegram 会话已失效（{auth_err}），已进入仅 Web/整理/MeTube 降级模式；可在「系统设置」重新登录",
                "media_downloader:main",
            )
            app.loop.run_until_complete(_run_web_only_loop())
            return

        _exec_loop()
    except KeyboardInterrupt:
        logger.info(_t("KeyboardInterrupt"))
    except Exception as e:
        logger.exception("{}", e)
    finally:
        app.is_running = False
        app.loop.run_until_complete(_stop_tg_runtime())
        logger.info(_t("Stopped!"))
        # check_for_updates(app.proxy)
        logger.info(f"{_t('update config')}......")
        app.update_config()
        logger.success(
            f"{_t('Updated last read message_id to config file')},"
            f"{_t('total download')} {app.total_download_task}, "
            f"{_t('total upload file')} "
            f"{app.cloud_drive_config.total_upload_success_file_count}"
        )


if __name__ == "__main__":
    if _check_config():
        main()
