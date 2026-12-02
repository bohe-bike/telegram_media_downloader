"""Unit tests for Emby / Jellyfin / Navidrome media server refresh dispatcher."""
import hashlib
import io
import json
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlparse

from module import media_server


class _FakeResponse:
    def __init__(self, status: int = 204, body: str = ""):
        self.status = status
        self._body = body.encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class MediaServerTestCase(unittest.TestCase):
    def setUp(self):
        self._orig = media_server.get_config()
        media_server.configure(media_server.MediaServerConfig())

    def tearDown(self):
        media_server.configure(self._orig)

    def test_disabled_or_unconfigured_returns_clean_error(self):
        cfg = media_server.MediaServerConfig()
        res = media_server.trigger_refresh(config=cfg)
        self.assertFalse(res["ok"])
        self.assertEqual(0, res["triggered"])

        res_force = media_server.trigger_refresh(force=True, config=cfg)
        self.assertFalse(res_force["ok"])
        self.assertIn("尚未配置", res_force["message"])

    def test_emby_jellyfin_and_navidrome_requests(self):
        cfg = media_server.assign_media_server_config(
            media_server.MediaServerConfig(),
            {
                "enable": True,
                "refresh_after_organize": True,
                "emby_url": "http://emby.local:8096/",
                "emby_api_key": "EMBY_KEY",
                "jellyfin_url": "http://jf.local:8096",
                "jellyfin_api_key": "JF_KEY",
                "navidrome_url": "http://navi.local:4533",
                "navidrome_username": "alice",
                "navidrome_password": "secret",
            },
        )

        captured = []

        def fake_urlopen(req, timeout=10.0):
            captured.append(req)
            if "navi.local" in req.full_url:
                return _FakeResponse(
                    200,
                    json.dumps({"subsonic-response": {"status": "ok", "version": "1.16.1"}}),
                )
            return _FakeResponse(204, "")

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = media_server.trigger_refresh(config=cfg)

        self.assertTrue(res["ok"])
        self.assertEqual(3, res["triggered"])
        self.assertEqual(["Emby", "Jellyfin", "Navidrome"], res["targets"])
        self.assertEqual(3, len(captured))

        emby_req, jf_req, navi_req = captured
        self.assertEqual("http://emby.local:8096/Library/Refresh", emby_req.full_url)
        self.assertEqual("POST", emby_req.get_method())
        self.assertEqual("EMBY_KEY", emby_req.get_header("X-emby-token"))

        self.assertEqual("http://jf.local:8096/Library/Refresh", jf_req.full_url)
        self.assertEqual("JF_KEY", jf_req.get_header("X-emby-token"))

        parsed = urlparse(navi_req.full_url)
        self.assertEqual("/rest/startScan", parsed.path)
        qs = parse_qs(parsed.query)
        self.assertEqual(["alice"], qs["u"])
        salt = qs["s"][0]
        expected_token = hashlib.md5(f"secret{salt}".encode("utf-8")).hexdigest()
        self.assertEqual([expected_token], qs["t"])

    def test_navidrome_subsonic_error_reported(self):
        cfg = media_server.MediaServerConfig()
        cfg.enable = True
        cfg.navidrome_url = "http://navi.local:4533"
        cfg.navidrome_username = "alice"
        cfg.navidrome_password = "bad"

        err_body = json.dumps(
            {
                "subsonic-response": {
                    "status": "failed",
                    "error": {"code": 40, "message": "Wrong username or password"},
                }
            }
        )
        with mock.patch(
            "urllib.request.urlopen", return_value=_FakeResponse(200, err_body)
        ):
            res = media_server.trigger_refresh(config=cfg)

        self.assertFalse(res["ok"])
        self.assertEqual(0, res["triggered"])
        self.assertIn("Wrong username or password", res["message"])

    def test_local_host_bypasses_http_proxy(self):
        self.assertTrue(media_server._is_local_host("http://192.168.1.10:8096"))
        self.assertTrue(media_server._is_local_host("http://emby:8096"))
        self.assertTrue(media_server._is_local_host("http://127.0.0.1:4533"))
        self.assertFalse(media_server._is_local_host("https://media.example.com"))

        cfg = media_server.MediaServerConfig()
        cfg.enable = True
        cfg.emby_url = "http://192.168.1.10:8096"
        cfg.emby_api_key = "KEY"

        fake_opener = mock.Mock()
        fake_opener.open.return_value = _FakeResponse(204, "")
        with mock.patch.dict("os.environ", {"http_proxy": "http://127.0.0.1:7890"}):
            with mock.patch("urllib.request.build_opener", return_value=fake_opener) as bo:
                res = media_server.trigger_refresh(config=cfg)
        self.assertTrue(res["ok"])
        bo.assert_called_once()
        fake_opener.open.assert_called_once()


if __name__ == "__main__":
    unittest.main()
