"""Unit tests for Web-driven Telegram login / re-login manager."""
import asyncio
import os
import shutil
import tempfile
import threading
import unittest

from module import tg_auth


class _FakeStorage:
    def __init__(self, session_file: str):
        self._session_file = session_file
        self.saved = False

    async def save(self):
        self.saved = True
        with open(self._session_file, "wb") as fh:
            fh.write(b"new-session-data")


class _FakeSentCode:
    def __init__(self, phone_code_hash: str = "hash123", code_type: str = "APP"):
        self.phone_code_hash = phone_code_hash
        self.type = type("_CodeType", (), {"name": code_type})()


class _FakeMe:
    def __init__(self, user_id: int = 123456, first_name: str = "Alice", username: str = "alice_tg"):
        self.id = user_id
        self.first_name = first_name
        self.last_name = ""
        self.username = username


class SessionPasswordNeeded(Exception):
    pass


class PhoneCodeInvalid(Exception):
    pass


class PhoneCodeExpired(Exception):
    pass


class PasswordHashInvalid(Exception):
    pass


class _FakeClient:
    def __init__(
        self,
        session_file: str,
        *,
        sign_in_exc=None,
        password_exc=None,
        require_2fa: bool = False,
    ):
        self.session_file = session_file
        self.storage = _FakeStorage(session_file)
        self.connected = False
        self.disconnected = False
        self.sign_in_exc = sign_in_exc
        self.password_exc = password_exc
        self.require_2fa = require_2fa
        self.sign_in_calls = 0

    async def connect(self):
        self.connected = True
        return False

    async def send_code(self, phone_number: str):
        return _FakeSentCode("hash_abc", "SMS")

    async def sign_in(self, phone_number: str, phone_code_hash: str, phone_code: str):
        self.sign_in_calls += 1
        if self.sign_in_exc is not None:
            exc = self.sign_in_exc
            if callable(exc):
                raise exc()
            raise exc
        if self.require_2fa:
            raise SessionPasswordNeeded("2FA required")
        return _FakeMe()

    async def check_password(self, password: str):
        if self.password_exc is not None:
            exc = self.password_exc
            if callable(exc):
                raise exc()
            raise exc
        return _FakeMe()

    async def get_me(self):
        return _FakeMe()

    async def disconnect(self):
        self.disconnected = True


class _FakeApp:
    def __init__(self, session_dir: str):
        self.api_id = 12345
        self.api_hash = "abcdef"
        self.proxy = None
        self.session_file_path = session_dir
        self.application_name = "media_downloader"
        self.start_timeout = 30


class TgAuthTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tg_auth_test_")
        self.app = _FakeApp(self.tmp)
        self.loop = asyncio.new_event_loop()
        self.loop_thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.loop_thread.start()
        self.events = []

    def tearDown(self):
        tg_auth.cancel()
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.loop_thread.join(timeout=3)
        self.loop.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _configure_with_client(self, **client_kwargs):
        staging_file = os.path.join(self.tmp, "media_downloader_relogin.session")
        created = []

        def factory(_app, _name):
            cli = _FakeClient(staging_file, **client_kwargs)
            created.append(cli)
            return cli

        async def before_replace():
            self.events.append("before")

        async def after_replace():
            self.events.append("after")
            return _FakeMe()

        tg_auth.configure(
            self.app,
            self.loop,
            client_factory=factory,
            before_replace=before_replace,
            after_replace=after_replace,
        )
        return created

    def test_phone_normalize_and_mask(self):
        self.assertEqual("+8613800138000", tg_auth.normalize_phone("86 138-0013-8000"))
        self.assertEqual("+8613800138000", tg_auth.normalize_phone("+86 (138) 00138000"))
        self.assertEqual("", tg_auth.normalize_phone("abc"))
        self.assertEqual("+86****8000", tg_auth.mask_phone("+8613800138000"))

    def test_send_code_and_sign_in_backs_up_and_swaps_session(self):
        target = os.path.join(self.tmp, "media_downloader.session")
        with open(target, "wb") as fh:
            fh.write(b"old-session")
        with open(target + "-journal", "wb") as fh:
            fh.write(b"old-journal")

        self._configure_with_client()
        tg_auth.set_auth_required("401 AUTH_KEY_UNREGISTERED")

        r1 = tg_auth.send_code("+86 13800138000")
        self.assertTrue(r1["ok"])
        self.assertEqual("code_sent", r1["status"]["step"])
        self.assertEqual("+86****8000", r1["status"]["phone_masked"])
        self.assertEqual("短信验证码", r1["status"]["code_type"])

        r2 = tg_auth.sign_in("12-345")
        self.assertTrue(r2["ok"])
        self.assertTrue(r2["status"]["connected"])
        self.assertFalse(r2["status"]["auth_required"])
        self.assertEqual(["before", "after"], self.events)

        with open(target, "rb") as fh:
            self.assertEqual(b"new-session-data", fh.read())
        self.assertFalse(os.path.exists(target + "-journal"))
        backups = [f for f in os.listdir(self.tmp) if f.startswith("media_downloader.session.bak.")]
        self.assertEqual(1, len(backups))
        with open(os.path.join(self.tmp, backups[0]), "rb") as fh:
            self.assertEqual(b"old-session", fh.read())

    def test_two_factor_password_flow_and_retry(self):
        created = self._configure_with_client(require_2fa=True)
        self.assertTrue(tg_auth.send_code("+8613800138000")["ok"])

        r_code = tg_auth.sign_in("12345")
        self.assertFalse(r_code["ok"])
        self.assertTrue(r_code["need_password"])
        self.assertEqual("password_required", r_code["status"]["step"])

        # First wrong 2FA password keeps session alive for retry
        created[0].password_exc = PasswordHashInvalid("bad pwd")
        r_bad = tg_auth.submit_password("wrong")
        self.assertFalse(r_bad["ok"])
        self.assertEqual("password_required", r_bad["status"]["step"])

        # Correct 2FA password succeeds
        created[0].password_exc = None
        r_ok = tg_auth.submit_password("correct")
        self.assertTrue(r_ok["ok"])
        self.assertTrue(r_ok["status"]["connected"])

    def test_invalid_code_keeps_pending_and_expired_resets(self):
        created = self._configure_with_client(sign_in_exc=PhoneCodeInvalid("bad code"))
        self.assertTrue(tg_auth.send_code("+8613800138000")["ok"])

        r_bad = tg_auth.sign_in("00000")
        self.assertFalse(r_bad["ok"])
        self.assertEqual("code_sent", r_bad["status"]["step"])
        self.assertFalse(created[0].disconnected)

        created[0].sign_in_exc = PhoneCodeExpired("expired")
        r_exp = tg_auth.sign_in("11111")
        self.assertFalse(r_exp["ok"])
        self.assertEqual("idle", r_exp["status"]["step"])
        self.assertTrue(created[0].disconnected)

    def test_cancel_cleans_staging_files(self):
        created = self._configure_with_client()
        self.assertTrue(tg_auth.send_code("+8613800138000")["ok"])
        staging_file = os.path.join(self.tmp, "media_downloader_relogin.session")
        with open(staging_file, "wb") as fh:
            fh.write(b"temp")

        res = tg_auth.cancel()
        self.assertTrue(res["ok"])
        self.assertEqual("idle", res["status"]["step"])
        self.assertTrue(created[0].disconnected)
        self.assertFalse(os.path.exists(staging_file))

    def test_preferred_dc_inference_and_timeout_message(self):
        import sqlite3

        # Falls back to DC 5 for +86 when no existing session exists
        base = os.path.join(self.tmp, "missing")
        self.assertEqual(5, tg_auth._read_preferred_dc(base, "+8613800138000"))
        self.assertEqual(0, tg_auth._read_preferred_dc(base, "+14155550100"))

        # Reads dc_id from existing session file
        sess = os.path.join(self.tmp, "existing.session")
        conn = sqlite3.connect(sess)
        conn.execute("CREATE TABLE sessions (dc_id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO sessions (dc_id) VALUES (4)")
        conn.commit()
        conn.close()
        self.assertEqual(4, tg_auth._read_preferred_dc(os.path.join(self.tmp, "existing"), "+8613800138000"))

        # Blank TimeoutError never formats to empty string
        self.assertEqual("TimeoutError", tg_auth._format_exception(TimeoutError()))


if __name__ == "__main__":
    unittest.main()
