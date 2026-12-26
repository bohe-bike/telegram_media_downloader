"""Web-driven Telegram account login / re-login manager.

Uses a staging Pyrogram session file (``<name>_relogin.session``) so an
existing ``media_downloader.session`` is never corrupted or deleted until the
new sign-in completes successfully. All Pyrogram coroutines run on the host
application's asyncio event loop.
"""
import asyncio
import concurrent.futures
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
from typing import Any, Awaitable, Callable, Dict, Optional

from module import web_log

logger = logging.getLogger(__name__)

_SQLITE_SIDE_SUFFIXES = ("-journal", "-wal", "-shm")
PENDING_TTL_SECONDS = 600.0
MAX_VERIFY_ATTEMPTS = 10

_CODE_TYPE_LABELS = {
    "APP": "Telegram 客户端消息",
    "SMS": "短信验证码",
    "CALL": "语音电话",
    "FLASH_CALL": "闪信/来电",
    "MISSED_CALL": "未接来电后几位",
    "EMAIL_CODE": "邮箱验证码",
    "FIREBASE_SMS": "短信验证码",
    "FRAGMENT_SMS": "Fragment 验证码",
}


def normalize_phone(raw: str) -> str:
    """Normalize a phone number to international ``+<digits>`` format."""
    cleaned = re.sub(r"[\s\-()（）]+", "", str(raw or "").strip())
    if not cleaned:
        return ""
    if cleaned.startswith("+"):
        digits = cleaned[1:]
    else:
        digits = cleaned
    if not digits.isdigit() or not (7 <= len(digits) <= 15):
        return ""
    return f"+{digits}"


def mask_phone(phone: str) -> str:
    """Return a masked representation such as ``+86****8000``."""
    clean = str(phone or "").strip()
    if not clean:
        return ""
    if len(clean) <= 6:
        return clean[:2] + "****"
    return f"{clean[:3]}****{clean[-4:]}"


def _format_code_type(raw_type: Any) -> str:
    name = getattr(raw_type, "name", "") or str(raw_type or "")
    key = name.split(".")[-1].upper()
    return _CODE_TYPE_LABELS.get(key, "Telegram 验证码")


def _format_user_name(me: Any) -> str:
    if me is None:
        return ""
    first = str(getattr(me, "first_name", "") or "").strip()
    last = str(getattr(me, "last_name", "") or "").strip()
    username = str(getattr(me, "username", "") or "").strip()
    full = " ".join(p for p in (first, last) if p).strip()
    if full and username:
        return f"{full} (@{username})"
    if username:
        return f"@{username}"
    return full


def _read_preferred_dc(target_base: str, phone: str) -> int:
    """Infer Telegram DC ID to avoid a slow DC2 -> PhoneMigrate roundtrip over proxy."""
    target_file = f"{target_base}.session"
    if os.path.isfile(target_file):
        try:
            conn = sqlite3.connect(f"file:{target_file}?mode=ro", uri=True)
            try:
                row = conn.execute("SELECT dc_id FROM sessions LIMIT 1").fetchone()
            finally:
                conn.close()
            if row and row[0] in (1, 2, 3, 4, 5):
                return int(row[0])
        except Exception:
            pass
    if str(phone or "").startswith("+86"):
        return 5
    return 0


async def _connect_staging_client(client: Any, preferred_dc: int) -> None:
    """Connect staging client directly to ``preferred_dc`` when supported."""
    if preferred_dc in (1, 2, 3, 4, 5):
        try:
            from pyrogram.session import Auth
            from module.pyrogram_extension import HookSession

            storage = getattr(client, "storage", None)
            if storage is not None and hasattr(storage, "dc_id") and hasattr(storage, "auth_key"):
                await storage.open()
                await storage.api_id(client.api_id)
                await storage.dc_id(preferred_dc)
                await storage.date(0)
                await storage.test_mode(client.test_mode)
                auth_key = await Auth(client, preferred_dc, client.test_mode).create()
                await storage.auth_key(auth_key)
                await storage.user_id(None)
                await storage.is_bot(None)
                client.session = HookSession(client, preferred_dc, auth_key, client.test_mode)
                client.session.start_timeout(getattr(client, "START_TIME_OUT", 60))
                await client.session.start()
                client.is_connected = True
                return
        except Exception as exc:
            logger.warning("Direct DC%s connect fallback to default connect: %s", preferred_dc, exc)
    await client.connect()


def _format_exception(exc: Exception) -> str:
    text = str(exc).strip()
    if text:
        return text
    return exc.__class__.__name__


def _remove_session_files(session_base: str) -> None:
    for suffix in ("", *_SQLITE_SIDE_SUFFIXES):
        path = f"{session_base}.session{suffix}"
        if os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass


def _swap_session_file(staging_base: str, target_base: str) -> str:
    """Back up ``target_base.session`` and atomically replace it with staging session."""
    staging_file = f"{staging_base}.session"
    target_file = f"{target_base}.session"
    if not os.path.isfile(staging_file):
        raise FileNotFoundError(f"临时会话文件不存在：{staging_file}")

    backup_path = ""
    if os.path.isfile(target_file):
        ts = time.strftime("%Y%m%d-%H%M%S")
        backup_path = f"{target_file}.bak.{ts}"
        if os.path.exists(backup_path):
            backup_path = f"{target_file}.bak.{ts}-{int(time.time() * 1000) % 1000}"
        shutil.copy2(target_file, backup_path)

    for suffix in _SQLITE_SIDE_SUFFIXES:
        side = f"{target_file}{suffix}"
        if os.path.exists(side):
            try:
                os.remove(side)
            except OSError:
                pass

    os.replace(staging_file, target_file)

    for suffix in _SQLITE_SIDE_SUFFIXES:
        side = f"{staging_base}.session{suffix}"
        if os.path.exists(side):
            try:
                os.remove(side)
            except OSError:
                pass
    return backup_path


def _default_client_factory(app: Any, session_name: str) -> Any:
    from module.pyrogram_extension import HookClient

    return HookClient(
        session_name,
        api_id=app.api_id,
        api_hash=app.api_hash,
        proxy=app.proxy,
        workdir=app.session_file_path,
        start_timeout=app.start_timeout,
        no_updates=True,
    )


class _TgAuthManager:
    def __init__(self) -> None:
        self._state_lock = threading.RLock()
        self._op_lock = threading.Lock()
        self._app: Any = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._client_factory: Callable[[Any, str], Any] = _default_client_factory
        self._before_replace: Optional[Callable[[], Awaitable[None]]] = None
        self._after_replace: Optional[Callable[[], Awaitable[Any]]] = None

        self._connected: bool = False
        self._auth_required: bool = False
        self._error: str = ""
        self._user_name: str = ""
        self._user_id: str = ""

        self._step: str = "idle"
        self._pending_client: Any = None
        self._pending_phone: str = ""
        self._phone_code_hash: str = ""
        self._code_type: str = ""
        self._pending_created_at: float = 0.0
        self._verify_attempts: int = 0

    def configure(
        self,
        app: Any,
        loop: Optional[asyncio.AbstractEventLoop],
        *,
        client_factory: Optional[Callable[[Any, str], Any]] = None,
        before_replace: Optional[Callable[[], Awaitable[None]]] = None,
        after_replace: Optional[Callable[[], Awaitable[Any]]] = None,
    ) -> None:
        with self._state_lock:
            self._app = app
            self._loop = loop
            if client_factory is not None:
                self._client_factory = client_factory
            if before_replace is not None:
                self._before_replace = before_replace
            if after_replace is not None:
                self._after_replace = after_replace

    def set_connected(self, me: Any = None) -> None:
        with self._state_lock:
            self._connected = True
            self._auth_required = False
            self._error = ""
            self._step = "idle"
            if me is not None:
                self._user_name = _format_user_name(me)
                uid = getattr(me, "id", "")
                self._user_id = str(uid) if uid else ""

    def set_auth_required(self, error: str) -> None:
        with self._state_lock:
            self._connected = False
            self._auth_required = True
            self._error = str(error or "Telegram 会话已失效").strip()
            self._user_name = ""
            self._user_id = ""
            if self._step == "authenticated":
                self._step = "idle"

    def set_disconnected(self, error: str = "") -> None:
        with self._state_lock:
            self._connected = False
            if error:
                self._error = str(error).strip()

    def _can_login(self) -> bool:
        app = self._app
        return bool(
            app is not None
            and self._loop is not None
            and getattr(app, "api_id", None)
            and getattr(app, "api_hash", None)
            and getattr(app, "session_file_path", "")
        )

    def _session_bases(self) -> tuple:
        session_dir = getattr(self._app, "session_file_path", "")
        app_name = getattr(self._app, "application_name", "media_downloader") or "media_downloader"
        staging_name = f"{app_name}_relogin"
        return (
            os.path.join(session_dir, staging_name),
            os.path.join(session_dir, app_name),
            staging_name,
        )

    def get_status(self) -> Dict[str, Any]:
        with self._state_lock:
            expired = (
                self._step in ("code_sent", "password_required")
                and self._pending_created_at > 0
                and (time.time() - self._pending_created_at) > PENDING_TTL_SECONDS
            )
            step = "idle" if expired else self._step
            return {
                "connected": self._connected,
                "auth_required": self._auth_required,
                "error": self._error,
                "step": step,
                "phone_masked": mask_phone(self._pending_phone) if step != "idle" else "",
                "code_type": self._code_type if step == "code_sent" else "",
                "user_name": self._user_name,
                "user_id": self._user_id,
                "can_login": self._can_login(),
            }

    def get_summary(self) -> Dict[str, Any]:
        with self._state_lock:
            return {
                "connected": self._connected,
                "auth_required": self._auth_required,
                "error": self._error,
                "user_name": self._user_name,
            }

    def _run_coro(self, coro: Awaitable[Any], timeout: float = 180.0) -> Any:
        loop = self._loop
        if loop is None:
            raise RuntimeError("Telegram 事件循环未就绪")
        if loop.is_closed():
            raise RuntimeError("Telegram 事件循环已关闭")
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return future.result(timeout=timeout)
        except (TimeoutError, concurrent.futures.TimeoutError):
            future.cancel()
            raise TimeoutError(f"等待 Telegram 响应超时（>{int(timeout)} 秒），请检查代理网络后重试")

    async def _cleanup_pending_async(self, *, remove_files: bool = True) -> None:
        with self._state_lock:
            client = self._pending_client
            self._pending_client = None
            self._pending_phone = ""
            self._phone_code_hash = ""
            self._code_type = ""
            self._pending_created_at = 0.0
            self._verify_attempts = 0
            if self._step in ("code_sent", "password_required"):
                self._step = "idle"

        if client is not None:
            try:
                await client.disconnect()
            except Exception:
                pass

        if remove_files and self._app is not None:
            staging_base, _, _ = self._session_bases()
            _remove_session_files(staging_base)

    def _check_pending_expired_locked(self) -> bool:
        return (
            self._pending_created_at > 0
            and (time.time() - self._pending_created_at) > PENDING_TTL_SECONDS
        )

    async def _finalize_login_async(self, client: Any) -> Dict[str, Any]:
        me = await client.get_me()
        storage = getattr(client, "storage", None)
        if storage is not None and hasattr(storage, "save"):
            try:
                await storage.save()
            except Exception:
                pass
        try:
            await client.disconnect()
        except Exception:
            pass

        with self._state_lock:
            self._pending_client = None
            self._pending_phone = ""
            self._phone_code_hash = ""
            self._code_type = ""
            self._pending_created_at = 0.0
            self._verify_attempts = 0
            self._step = "idle"

        if self._before_replace is not None:
            try:
                await self._before_replace()
            except Exception as exc:
                logger.warning("before_replace hook warning: %s", exc)

        staging_base, target_base, _ = self._session_bases()
        try:
            backup_path = _swap_session_file(staging_base, target_base)
            if backup_path:
                logger.info("Backed up previous Telegram session to %s", backup_path)
        except Exception as exc:
            msg = f"保存新的 Telegram 会话文件失败：{exc}"
            web_log.append_log("ERROR", msg, "module.tg_auth:_finalize_login_async")
            return {"ok": False, "message": msg, "status": self.get_status()}

        # Hot-activate the new session without requiring a container restart.
        if self._after_replace is not None:
            try:
                active_me = await self._after_replace()
                self.set_connected(active_me if active_me is not None else me)
            except Exception as exc:
                err_msg = f"Telegram 登录凭证已保存，但热启动失败（重启容器即可生效）：{exc}"
                with self._state_lock:
                    self._connected = False
                    self._auth_required = False
                    self._error = err_msg
                    self._user_name = _format_user_name(me)
                    uid = getattr(me, "id", "")
                    self._user_id = str(uid) if uid else ""
                web_log.append_log("WARNING", err_msg, "module.tg_auth:_finalize_login_async")
                return {"ok": True, "restarted_needed": True, "message": err_msg, "status": self.get_status()}
        else:
            self.set_connected(me)

        display = self._user_name or self._user_id or "当前账号"
        msg = f"Telegram 登录成功：{display}（已自动恢复下载服务）"
        web_log.append_log("INFO", msg, "module.tg_auth:_finalize_login_async")
        return {"ok": True, "message": msg, "status": self.get_status()}

    def _map_pyrogram_error(self, exc: Exception, fallback_prefix: str) -> tuple:
        cls_name = exc.__class__.__name__
        if cls_name == "PhoneNumberInvalid":
            return "手机号格式无效，请包含国家区号（例如 +8613800138000）", False
        if cls_name == "PhoneNumberBanned":
            return "该手机号已被 Telegram 封禁", False
        if cls_name == "PhoneNumberFlood":
            return "该手机号请求验证码过于频繁，请稍后再试", False
        if cls_name == "PhoneCodeInvalid":
            return "验证码错误，请重新输入", True
        if cls_name == "PhoneCodeEmpty":
            return "请输入验证码", True
        if cls_name == "PhoneCodeExpired":
            return "验证码已过期，请重新发送验证码", False
        if cls_name == "PasswordHashInvalid":
            return "两步验证密码错误，请重新输入", True
        if cls_name == "FloodWait":
            wait_sec = getattr(exc, "value", "")
            return f"触发 Telegram 频率限制，请等待 {wait_sec} 秒后再试", False
        if cls_name == "ApiIdInvalid":
            return "api_id / api_hash 配置无效，请检查 config.yaml", False
        return f"{fallback_prefix}：{_format_exception(exc)}", False

    def send_code(self, phone_number: str) -> Dict[str, Any]:
        if not self._can_login():
            return {
                "ok": False,
                "message": "当前环境未配置 api_id / api_hash 或事件循环未就绪，无法发起登录",
                "status": self.get_status(),
            }
        phone = normalize_phone(phone_number)
        if not phone:
            return {
                "ok": False,
                "message": "请输入有效的手机号（包含国家区号，例如 +8613800138000）",
                "status": self.get_status(),
            }
        if not self._op_lock.acquire(blocking=False):
            return {"ok": False, "message": "正在处理上一条登录请求，请稍候", "status": self.get_status()}
        try:
            async def _do() -> Dict[str, Any]:
                await self._cleanup_pending_async(remove_files=True)
                staging_base, target_base, staging_name = self._session_bases()
                _remove_session_files(staging_base)
                preferred_dc = _read_preferred_dc(target_base, phone)
                client = self._client_factory(self._app, staging_name)
                try:
                    t0 = time.time()
                    await _connect_staging_client(client, preferred_dc)
                    t_conn = time.time() - t0
                    sent = await client.send_code(phone)
                    logger.info(
                        "Telegram Web login send_code succeeded (dc=%s, connect=%.1fs, total=%.1fs)",
                        preferred_dc or "default",
                        t_conn,
                        time.time() - t0,
                    )
                except Exception as exc:
                    try:
                        await client.disconnect()
                    except Exception:
                        pass
                    _remove_session_files(staging_base)
                    err_msg, _ = self._map_pyrogram_error(exc, "发送验证码失败")
                    web_log.append_log(
                        "WARNING",
                        f"Telegram Web login send_code failed for {mask_phone(phone)}: {_format_exception(exc)}",
                        "module.tg_auth:send_code",
                    )
                    return {"ok": False, "message": err_msg, "status": self.get_status()}

                code_type = _format_code_type(getattr(sent, "type", ""))
                with self._state_lock:
                    self._pending_client = client
                    self._pending_phone = phone
                    self._phone_code_hash = str(getattr(sent, "phone_code_hash", "") or "")
                    self._code_type = code_type
                    self._pending_created_at = time.time()
                    self._verify_attempts = 0
                    self._step = "code_sent"

                msg = f"验证码已通过「{code_type}」发送至 {mask_phone(phone)}，请在 10 分钟内输入"
                web_log.append_log("INFO", msg, "module.tg_auth:send_code")
                return {"ok": True, "message": msg, "status": self.get_status()}

            return self._run_coro(_do(), timeout=180.0)
        except Exception as exc:
            err = _format_exception(exc)
            web_log.append_log(
                "WARNING",
                f"Telegram Web login send_code outer error: {err}",
                "module.tg_auth:send_code",
            )
            return {"ok": False, "message": f"发送验证码超时或失败：{err}", "status": self.get_status()}
        finally:
            self._op_lock.release()

    def sign_in(self, code: str) -> Dict[str, Any]:
        clean_code = re.sub(r"[\s\-]+", "", str(code or "").strip())
        if not clean_code:
            return {"ok": False, "message": "请输入验证码", "status": self.get_status()}
        if not self._op_lock.acquire(blocking=False):
            return {"ok": False, "message": "正在验证中，请稍候", "status": self.get_status()}
        try:
            async def _do() -> Dict[str, Any]:
                with self._state_lock:
                    client = self._pending_client
                    phone = self._pending_phone
                    code_hash = self._phone_code_hash
                    expired = self._check_pending_expired_locked()
                    attempts = self._verify_attempts
                if client is None or not phone or not code_hash or expired:
                    await self._cleanup_pending_async(remove_files=True)
                    return {
                        "ok": False,
                        "message": "验证会话不存在或已过期，请重新发送验证码",
                        "status": self.get_status(),
                    }
                if attempts >= MAX_VERIFY_ATTEMPTS:
                    await self._cleanup_pending_async(remove_files=True)
                    return {
                        "ok": False,
                        "message": "验证码尝试次数过多，请重新发送验证码",
                        "status": self.get_status(),
                    }

                try:
                    await client.sign_in(phone, code_hash, clean_code)
                except Exception as exc:
                    if exc.__class__.__name__ == "SessionPasswordNeeded":
                        with self._state_lock:
                            self._step = "password_required"
                            self._verify_attempts = 0
                        return {
                            "ok": False,
                            "need_password": True,
                            "message": "该账号已开启两步验证，请输入 Telegram 云端密码",
                            "status": self.get_status(),
                        }
                    err_msg, keep_pending = self._map_pyrogram_error(exc, "验证码校验失败")
                    if keep_pending:
                        with self._state_lock:
                            self._verify_attempts += 1
                    else:
                        await self._cleanup_pending_async(remove_files=True)
                    return {"ok": False, "message": err_msg, "status": self.get_status()}

                return await self._finalize_login_async(client)

            return self._run_coro(_do(), timeout=120.0)
        except Exception as exc:
            return {"ok": False, "message": f"验证超时或失败：{_format_exception(exc)}", "status": self.get_status()}
        finally:
            self._op_lock.release()

    def submit_password(self, password: str) -> Dict[str, Any]:
        if not password:
            return {"ok": False, "message": "请输入两步验证密码", "status": self.get_status()}
        if not self._op_lock.acquire(blocking=False):
            return {"ok": False, "message": "正在验证中，请稍候", "status": self.get_status()}
        try:
            async def _do() -> Dict[str, Any]:
                with self._state_lock:
                    client = self._pending_client
                    step = self._step
                    expired = self._check_pending_expired_locked()
                    attempts = self._verify_attempts
                if client is None or step != "password_required" or expired:
                    await self._cleanup_pending_async(remove_files=True)
                    return {
                        "ok": False,
                        "message": "验证会话不存在或已过期，请重新发送验证码",
                        "status": self.get_status(),
                    }
                if attempts >= MAX_VERIFY_ATTEMPTS:
                    await self._cleanup_pending_async(remove_files=True)
                    return {
                        "ok": False,
                        "message": "密码尝试次数过多，请重新发起登录",
                        "status": self.get_status(),
                    }

                try:
                    await client.check_password(password)
                except Exception as exc:
                    err_msg, keep_pending = self._map_pyrogram_error(exc, "两步验证失败")
                    if keep_pending:
                        with self._state_lock:
                            self._verify_attempts += 1
                    else:
                        await self._cleanup_pending_async(remove_files=True)
                    return {"ok": False, "message": err_msg, "status": self.get_status()}

                return await self._finalize_login_async(client)

            return self._run_coro(_do(), timeout=120.0)
        except Exception as exc:
            return {"ok": False, "message": f"两步验证超时或失败：{_format_exception(exc)}", "status": self.get_status()}
        finally:
            self._op_lock.release()

    def cancel(self) -> Dict[str, Any]:
        if not self._op_lock.acquire(blocking=False):
            return {"ok": False, "message": "正在处理上一条登录请求，请稍候", "status": self.get_status()}
        try:
            if self._loop is not None and not self._loop.is_closed():
                self._run_coro(self._cleanup_pending_async(remove_files=True), timeout=20.0)
            else:
                with self._state_lock:
                    self._pending_client = None
                    self._pending_phone = ""
                    self._phone_code_hash = ""
                    self._code_type = ""
                    self._pending_created_at = 0.0
                    self._verify_attempts = 0
                    if self._step in ("code_sent", "password_required"):
                        self._step = "idle"
            return {"ok": True, "message": "已取消本次登录流程", "status": self.get_status()}
        except Exception as exc:
            return {"ok": False, "message": f"取消失败：{exc}", "status": self.get_status()}
        finally:
            self._op_lock.release()


_manager = _TgAuthManager()


def configure(
    app: Any,
    loop: Optional[asyncio.AbstractEventLoop],
    *,
    client_factory: Optional[Callable[[Any, str], Any]] = None,
    before_replace: Optional[Callable[[], Awaitable[None]]] = None,
    after_replace: Optional[Callable[[], Awaitable[Any]]] = None,
) -> None:
    _manager.configure(
        app,
        loop,
        client_factory=client_factory,
        before_replace=before_replace,
        after_replace=after_replace,
    )


def set_connected(me: Any = None) -> None:
    _manager.set_connected(me)


def set_auth_required(error: str) -> None:
    _manager.set_auth_required(error)


def set_disconnected(error: str = "") -> None:
    _manager.set_disconnected(error)


def get_status() -> Dict[str, Any]:
    return _manager.get_status()


def get_summary() -> Dict[str, Any]:
    return _manager.get_summary()


def send_code(phone_number: str) -> Dict[str, Any]:
    return _manager.send_code(phone_number)


def sign_in(code: str) -> Dict[str, Any]:
    return _manager.sign_in(code)


def submit_password(password: str) -> Dict[str, Any]:
    return _manager.submit_password(password)


def cancel() -> Dict[str, Any]:
    return _manager.cancel()
