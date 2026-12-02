"""Unit tests for the MeTube (yt-dlp Web UI) bridge."""
import json
import unittest
from unittest import mock

from module import metube


class _FakeResponse:
    def __init__(self, status: int = 200, body: str = ""):
        self.status = status
        self._body = body.encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class MeTubeTestCase(unittest.TestCase):
    def setUp(self):
        self._orig = metube.get_config()
        metube.configure(metube.MeTubeConfig())

    def tearDown(self):
        metube.configure(self._orig)

    def test_disabled_or_missing_url_returns_error(self):
        res = metube.add_downloads(["https://youtu.be/abc"])
        self.assertFalse(res["ok"])
        self.assertIn("未启用", res["message"])

        cfg = metube.MeTubeConfig()
        cfg.enable = True
        res2 = metube.add_downloads(["https://youtu.be/abc"], config=cfg)
        self.assertFalse(res2["ok"])
        self.assertIn("服务地址", res2["message"])

    def test_add_downloads_and_check_connection(self):
        cfg = metube.assign_metube_config(
            metube.MeTubeConfig(),
            {
                "enable": True,
                "url": "http://metube:8081/",
                "default_quality": "1080",
                "default_format": "mp4",
                "default_folder": "yt",
            },
        )
        captured = []

        def fake_urlopen(req, timeout=12.0):
            captured.append(req)
            if req.full_url.endswith("/history"):
                return _FakeResponse(200, json.dumps({"done": [], "queue": [{"id": "1"}]}))
            return _FakeResponse(200, json.dumps({"status": "ok"}))

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            conn = metube.check_connection(config=cfg)
            self.assertTrue(conn["ok"])
            self.assertEqual(1, conn["queue"])

            res = metube.add_downloads(
                ["https://www.youtube.com/watch?v=1", "https://youtu.be/2"],
                fmt="mp3",
                config=cfg,
            )

        self.assertTrue(res["ok"])
        self.assertEqual(2, res["queued"])
        self.assertEqual(3, len(captured))
        add_req = captured[1]
        self.assertEqual("http://metube:8081/add", add_req.full_url)
        body = json.loads(add_req.data.decode("utf-8"))
        self.assertEqual("mp3", body["format"])
        self.assertEqual("best", body["quality"])
        self.assertEqual("yt", body["folder"])

    def test_metube_error_response_is_surfaced(self):
        cfg = metube.MeTubeConfig()
        cfg.enable = True
        cfg.url = "http://metube:8081"
        with mock.patch(
            "urllib.request.urlopen",
            return_value=_FakeResponse(
                200, json.dumps({"status": "error", "msg": "Unsupported URL"})
            ),
        ):
            res = metube.add_downloads(["https://example.invalid/x"], config=cfg)
        self.assertFalse(res["ok"])
        self.assertEqual(0, res["queued"])
        self.assertIn("Unsupported URL", res["message"])


if __name__ == "__main__":
    unittest.main()
