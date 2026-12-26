"""Unit tests for the built-in X Likes (gallery-dl) module."""
import csv
import io
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from module import x_likes


def _make_dump_entries(tweet_id="2125190250104312173", author="alice_dev", nick="Alice", content="测试推文\n第二行"):
    tweet_meta = {
        "tweet_id": int(tweet_id),
        "author": {"name": author, "nick": nick},
        "date": "2026-12-01 12:30:00",
        "content": content,
        "favorite_count": 420,
        "retweet_count": 35,
        "view_count": 12000,
    }
    media_meta = dict(tweet_meta)
    media_meta.update(
        {
            "num": 1,
            "filename": f"20261201_{author}_测试推文_{tweet_id}_1",
            "extension": "mp4",
        }
    )
    img_meta = dict(tweet_meta)
    img_meta.update(
        {
            "num": 2,
            "filename": f"20261201_{author}_测试推文_{tweet_id}_2",
            "extension": "jpg",
        }
    )
    return [
        [2, tweet_meta],
        [3, "https://video.twimg.com/ext_tw_video/1.mp4", media_meta],
        [3, "https://pbs.twimg.com/media/2.jpg", img_meta],
    ]


class _FakeStream:
    def __init__(self, lines):
        self._lines = list(lines)
        self._idx = 0

    def readline(self):
        if self._idx >= len(self._lines):
            return ""
        val = self._lines[self._idx]
        self._idx += 1
        return val


class _FakePopen:
    def __init__(self, stdout_lines=None, stderr_lines=None, returncode=0, block_event=None):
        self._stdout_lines = list(stdout_lines or [])
        self._stderr_lines = list(stderr_lines or [])
        self.stdout = _FakeStream(self._stdout_lines)
        self.stderr = _FakeStream(self._stderr_lines)
        self._final_rc = returncode
        self.returncode = None
        self._block_event = block_event
        self.terminated = False
        self.killed = False

    def communicate(self, timeout=None):
        if self._block_event is not None:
            self._block_event.wait(timeout=timeout or 5.0)
        self.returncode = self._final_rc
        return "".join(self._stdout_lines), "".join(self._stderr_lines)

    def poll(self):
        if self._block_event is not None and not self._block_event.is_set():
            return None
        if self.returncode is None and self._block_event is None:
            self.returncode = self._final_rc
        return self.returncode

    def wait(self, timeout=None):
        if self._block_event is not None:
            self._block_event.wait(timeout=timeout or 5.0)
        self.returncode = self._final_rc
        return self.returncode

    def terminate(self):
        self.terminated = True
        self._final_rc = -15
        if self._block_event is not None:
            self._block_event.set()

    def kill(self):
        self.killed = True
        self._final_rc = -9
        if self._block_event is not None:
            self._block_event.set()


class XLikesConfigTestCase(unittest.TestCase):
    def setUp(self):
        x_likes.reset()

    def tearDown(self):
        x_likes.reset()

    def test_config_assignment_clamping_and_serialization(self):
        cfg = x_likes.XLikesConfig()
        x_likes.assign_x_likes_config(
            cfg,
            {
                "enable": "true",
                "download_dir": "  /data/downloads/x-likes  ",
                "data_dir": " /data/x_likes ",
                "cookies_file": " /data/x_cookies.txt ",
                "cookies_from_browser": "FIREFOX",
                "video_only": False,
                "auto_sync_enable": 1,
                "auto_sync_interval_minutes": 1,  # clamped to 5
                "auto_sync_max_posts": 99999,  # clamped to 10000
                "sleep_request_min": 0.01,  # clamped to 0.2
                "sleep_request_max": 0.1,  # clamped to >= sleep_min
                "archive_by_author": "0",
            },
        )
        d = x_likes.x_likes_config_to_dict(cfg)
        self.assertTrue(d["enable"])
        self.assertEqual(d["download_dir"], "/data/downloads/x-likes")
        self.assertEqual(d["data_dir"], "/data/x_likes")
        self.assertEqual(d["cookies_file"], "/data/x_cookies.txt")
        self.assertEqual(d["cookies_from_browser"], "firefox")
        self.assertFalse(d["video_only"])
        self.assertTrue(d["auto_sync_enable"])
        self.assertEqual(d["auto_sync_interval_minutes"], 5)
        self.assertEqual(d["auto_sync_max_posts"], 10000)
        self.assertEqual(d["sleep_request_min"], 0.2)
        self.assertEqual(d["sleep_request_max"], 0.2)
        self.assertFalse(d["archive_by_author"])

        x_likes.assign_x_likes_config(
            cfg,
            {
                "auto_sync_interval_minutes": 9999,
                "auto_sync_max_posts": -5,
                "sleep_request_min": 3.0,
                "cookies_from_browser": "--exec evil",
            },
        )
        self.assertEqual(cfg.auto_sync_interval_minutes, 1440)
        self.assertEqual(cfg.auto_sync_max_posts, 0)
        self.assertEqual(cfg.sleep_request_min, 3.0)
        self.assertGreaterEqual(cfg.sleep_request_max, 3.0)
        self.assertEqual(cfg.cookies_from_browser, "")

    def test_format_proxy_url(self):
        self.assertEqual(x_likes.format_proxy_url(None), "")
        self.assertEqual(x_likes.format_proxy_url({}), "")
        self.assertEqual(
            x_likes.format_proxy_url({"scheme": "socks5", "hostname": "127.0.0.1", "port": 1080}),
            "socks5://127.0.0.1:1080",
        )
        self.assertEqual(
            x_likes.format_proxy_url(
                {"scheme": "http", "hostname": "proxy.local", "port": 7890, "username": "u", "password": "p@1"}
            ),
            "http://u:p%401@proxy.local:7890",
        )
        self.assertEqual(
            x_likes.format_proxy_url({"scheme": "http", "hostname": "::1", "port": 8080}),
            "http://[::1]:8080",
        )
        self.assertEqual(
            x_likes.format_proxy_url({"scheme": "ftp", "hostname": "127.0.0.1", "port": 21}),
            "",
        )

    def test_get_gallery_dl_info_detects_installed_version(self):
        info = x_likes.get_gallery_dl_info()
        self.assertTrue(info["available"], f"Expected gallery-dl to be detected: {info}")
        self.assertIn("1.32.21", info["version"])
        self.assertTrue(info["command"])


class XLikesBuilderTestCase(unittest.TestCase):
    def setUp(self):
        x_likes.reset()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        x_likes.reset()
        self.tmp.cleanup()

    def test_build_gallery_dl_config(self):
        cfg = x_likes.XLikesConfig()
        cfg.sleep_request_min = 1.0
        cfg.sleep_request_max = 2.5
        gd_cfg = x_likes.build_gallery_dl_config(cfg)
        self.assertEqual(gd_cfg["extractor"]["sleep-request"], [1.0, 2.5])
        tw = gd_cfg["extractor"]["twitter"]
        self.assertTrue(tw["videos"])
        self.assertFalse(tw["previews"])
        self.assertFalse(tw["retweets"])
        self.assertFalse(tw["replies"])
        self.assertFalse(tw["quoted"])
        self.assertTrue(tw["transform"])
        self.assertEqual(
            tw["filename"],
            "{date:%Y%m%d}_{author[name]}_{content:.40}_{tweet_id}_{num}.{extension}",
        )
        self.assertNotIn("archive-format", tw)
        self.assertEqual(gd_cfg["downloader"], {"retries": 5, "timeout": 30.0, "part": True})
        self.assertEqual(gd_cfg["output"], {"mode": "auto", "progress": True})

        scan_cfg = x_likes.build_gallery_dl_config(cfg, sleep_min=0.2, sleep_max=0.2)
        self.assertEqual(scan_cfg["extractor"]["sleep-request"], [0.2, 0.2])

    def test_build_gallery_dl_args_and_cookie_priority(self):
        cfg = x_likes.XLikesConfig()
        cfg.download_dir = str(self.root / "downloads")
        cfg.data_dir = str(self.root / "data")
        cfg.cookies_file = str(self.root / "cookies.txt")
        cfg.cookies_from_browser = "firefox"

        # Cookie file missing -> fallback to cookies_from_browser
        args = x_likes.build_gallery_dl_args(
            cfg,
            config_path=str(self.root / "gd.json"),
            since="2026-01-01",
            until="2026-12-31 18:30",
            skip_posts=10,
            max_posts=50,
            video_only=True,
            fast_stop=True,
            dump_json=False,
            proxy_url="socks5://127.0.0.1:1080",
        )
        self.assertIn("--cookies-from-browser", args)
        self.assertNotIn("--cookies", args)
        self.assertEqual(args[args.index("--download-archive") + 1], str(x_likes.archive_db_path(cfg)))
        self.assertNotEqual(
            Path(args[args.index("--download-archive") + 1]).parent,
            Path(cfg.download_dir),
        )
        self.assertEqual(args[args.index("--post-range") + 1], "11-60")
        self.assertEqual(
            args[args.index("--post-filter") + 1],
            "abort() if date < datetime(2026,1,1) else (date >= datetime(2026,1,1) and date <= datetime(2026,12,31,18,30))",
        )
        self.assertEqual(args[args.index("--filter") + 1], "extension in ('mp4','m3u8','webm')")
        self.assertEqual(args[args.index("--proxy") + 1], "socks5://127.0.0.1:1080")
        self.assertEqual(args[-1], "https://x.com/i/history/likes")

        # Cookie file exists -> takes priority over browser mode
        Path(cfg.cookies_file).write_text("dummy", encoding="utf-8")
        args2 = x_likes.build_gallery_dl_args(
            cfg,
            config_path=str(self.root / "gd.json"),
            skip_posts=20,
            max_posts=0,
            video_only=False,
            dump_json=True,
        )
        self.assertIn("--cookies", args2)
        self.assertNotIn("--cookies-from-browser", args2)
        self.assertEqual(args2[args2.index("--post-range") + 1], "21-")
        self.assertNotIn("--filter", args2)
        self.assertIn("--dump-json", args2)

    def test_build_gallery_dl_args_rejects_date_injection(self):
        cfg = x_likes.XLikesConfig()
        cfg.download_dir = str(self.root / "downloads")
        cfg.data_dir = str(self.root / "data")
        bad_dates = [
            "2026-01-01) or __import__('os').system('id')",
            "2026/01/01",
            "2026-13-01",
            "2026-01-01 25:00",
            "not-a-date",
        ]
        for bad in bad_dates:
            with self.assertRaises(ValueError, msg=f"Should reject {bad!r}"):
                x_likes.build_gallery_dl_args(cfg, config_path="gd.json", since=bad)
            with self.assertRaises(ValueError, msg=f"Should reject {bad!r}"):
                x_likes.build_gallery_dl_args(cfg, config_path="gd.json", until=bad)


class XLikesCookieAndArchiveTestCase(unittest.TestCase):
    def setUp(self):
        x_likes.reset()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = x_likes.XLikesConfig()
        self.cfg.data_dir = str(self.root / "data")
        self.cfg.download_dir = str(self.root / "downloads")
        self.cfg.cookies_file = str(self.root / "sessions" / "x_cookies.txt")

    def tearDown(self):
        x_likes.reset()
        self.tmp.cleanup()

    def test_cookie_lifecycle_and_validation(self):
        st0 = x_likes.get_cookie_status(self.cfg)
        self.assertFalse(st0["exists"])
        self.assertFalse(st0["ready"])
        self.assertEqual(st0["source"], "none")

        # Reject invalid tokens with whitespace/newlines
        bad = x_likes.save_cookies_from_tokens("abc\nevil", "ct0val", self.cfg)
        self.assertFalse(bad["ok"])

        saved = x_likes.save_cookies_from_tokens("tok_123", "ct0_456", self.cfg)
        self.assertTrue(saved["ok"])
        content = Path(self.cfg.cookies_file).read_text(encoding="utf-8")
        self.assertTrue(content.startswith("# Netscape HTTP Cookie File"))
        self.assertIn(".x.com\tTRUE\t/\tTRUE\t", content)
        self.assertIn(".twitter.com\tTRUE\t/\tTRUE\t", content)
        self.assertIn("\tauth_token\ttok_123", content)
        self.assertIn("\tct0\tct0_456", content)

        st1 = x_likes.get_cookie_status(self.cfg)
        self.assertTrue(st1["exists"])
        self.assertTrue(st1["has_auth_token"])
        self.assertTrue(st1["has_ct0"])
        self.assertEqual(st1["source"], "file")
        self.assertTrue(st1["ready"])

        # Reject cookies.txt missing ct0
        missing_ct0 = "# Netscape HTTP Cookie File\n.x.com\tTRUE\t/\tTRUE\t1999999999\tauth_token\tabc\n"
        res_bad = x_likes.save_cookies_txt(missing_ct0, self.cfg)
        self.assertFalse(res_bad["ok"])
        self.assertIn("ct0", res_bad["message"])

        # Accept #HttpOnly_ prefixed lines
        httponly_txt = (
            "# Netscape HTTP Cookie File\n"
            "#HttpOnly_.x.com\tTRUE\t/\tTRUE\t1999999999\tauth_token\tabc_http_only\n"
            ".x.com\tTRUE\t/\tTRUE\t1999999999\tct0\tdef_ct0\n"
        )
        res_ok = x_likes.save_cookies_txt(httponly_txt, self.cfg)
        self.assertTrue(res_ok["ok"])
        self.assertTrue(res_ok["status"]["ready"])

        # Clear cookies
        cleared = x_likes.clear_cookies(self.cfg)
        self.assertTrue(cleared["ok"])
        self.assertFalse(x_likes.get_cookie_status(self.cfg)["exists"])

    def test_test_cookies_mock_runner(self):
        x_likes.save_cookies_from_tokens("tok_123", "ct0_456", self.cfg)

        def ok_runner(cmd, **kwargs):
            return mock.Mock(returncode=0, stdout=json.dumps(_make_dump_entries()), stderr="")

        res_ok = x_likes.test_cookies(self.cfg, runner=ok_runner)
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["posts"], 1)

        def auth_runner(cmd, **kwargs):
            return mock.Mock(returncode=4, stdout="", stderr="twitter: [error] HttpError 401 Unauthorized")

        res_auth = x_likes.test_cookies(self.cfg, runner=auth_runner)
        self.assertFalse(res_auth["ok"])
        self.assertEqual(res_auth["code"], "auth_error")

        def rate_runner(cmd, **kwargs):
            return mock.Mock(returncode=4, stdout="", stderr="429 Too Many Requests (rate limit)")

        res_rate = x_likes.test_cookies(self.cfg, runner=rate_runner)
        self.assertFalse(res_rate["ok"])
        self.assertEqual(res_rate["code"], "rate_limit")

        def proxy_runner(cmd, **kwargs):
            return mock.Mock(returncode=4, stdout="", stderr="ProxyError: Cannot connect to proxy")

        res_proxy = x_likes.test_cookies(self.cfg, runner=proxy_runner)
        self.assertFalse(res_proxy["ok"])
        self.assertEqual(res_proxy["code"], "proxy_error")

    def test_archive_without_rowid_merge_and_reject_invalid(self):
        src = self.root / "legacy_archive.sqlite3"
        conn = sqlite3.connect(str(src))
        conn.execute("CREATE TABLE archive (entry TEXT PRIMARY KEY) WITHOUT ROWID")
        conn.executemany(
            "INSERT INTO archive (entry) VALUES (?)",
            [
                ("twitter1502640593901527042_0_1",),
                ("twitter1502640593901527043_0_1",),
            ],
        )
        conn.commit()
        conn.close()

        res1 = x_likes.import_archive_sqlite(src, self.cfg)
        self.assertTrue(res1["ok"])
        self.assertEqual(res1["imported"], 2)
        self.assertEqual(res1["skipped"], 0)
        self.assertEqual(res1["total"], 2)

        # Verify WITHOUT ROWID schema on target
        dst = x_likes.archive_db_path(self.cfg)
        dconn = sqlite3.connect(str(dst))
        ddl = dconn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='archive'"
        ).fetchone()[0]
        dconn.close()
        self.assertIn("WITHOUT ROWID", ddl.upper())

        # Merge again via bytes with 1 overlapping + 1 new entry
        src2 = self.root / "new_archive.sqlite3"
        conn2 = sqlite3.connect(str(src2))
        conn2.execute("CREATE TABLE archive (entry TEXT PRIMARY KEY) WITHOUT ROWID")
        conn2.executemany(
            "INSERT INTO archive (entry) VALUES (?)",
            [
                ("twitter1502640593901527042_0_1",),
                ("twitter1502640593901527044_0_1",),
            ],
        )
        conn2.commit()
        conn2.close()

        res2 = x_likes.import_archive_bytes(src2.read_bytes(), self.cfg)
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["imported"], 1)
        self.assertEqual(res2["skipped"], 1)
        self.assertEqual(res2["total"], 3)

        stats = x_likes.get_archive_stats(self.cfg)
        self.assertTrue(stats["exists"])
        self.assertEqual(stats["count"], 3)
        self.assertGreater(stats["size_bytes"], 0)

        # Reject invalid header / empty bytes / SQLite without archive table
        self.assertFalse(x_likes.import_archive_bytes(b"", self.cfg)["ok"])
        self.assertFalse(x_likes.import_archive_bytes(b"not a sqlite file", self.cfg)["ok"])

        bad_db = self.root / "wrong_table.sqlite3"
        bconn = sqlite3.connect(str(bad_db))
        bconn.execute("CREATE TABLE other (id TEXT)")
        bconn.commit()
        bconn.close()
        self.assertFalse(x_likes.import_archive_bytes(bad_db.read_bytes(), self.cfg)["ok"])


class XLikesMetadataTestCase(unittest.TestCase):
    def setUp(self):
        x_likes.reset()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = x_likes.XLikesConfig()
        self.cfg.data_dir = str(self.root / "data")

    def tearDown(self):
        x_likes.reset()
        self.tmp.cleanup()

    def test_parse_tweet_id_from_filename(self):
        self.assertEqual(
            x_likes.parse_tweet_id_from_filename("2125190250104312173_1.mp4"),
            ("2125190250104312173", "1"),
        )
        self.assertEqual(
            x_likes.parse_tweet_id_from_filename("20261201_alice_hello_2125190250104312173_2.webm"),
            ("2125190250104312173", "2"),
        )
        self.assertEqual(
            x_likes.parse_tweet_id_from_filename("/tmp/x/pic_2125190250104312173_1.webp"),
            ("2125190250104312173", "1"),
        )
        self.assertIsNone(x_likes.parse_tweet_id_from_filename("normal_video.mp4"))

    def test_record_lookup_nfo_list_and_csv(self):
        entries = _make_dump_entries()
        count = x_likes.record_dump_json_entries(entries, self.cfg)
        self.assertEqual(count, 1)

        # Lookup by filename containing tweet_id
        media_path = self.root / "20261201_alice_dev_测试推文_2125190250104312173_1.mp4"
        tweet = x_likes.lookup_tweet_for_path(media_path, self.cfg)
        self.assertIsNotNone(tweet)
        self.assertEqual(tweet["author"], "alice_dev")
        self.assertEqual(tweet["content"], "测试推文\n第二行")

        # Lookup by stored media filename fallback (without tweet id in name)
        nfo = x_likes.lookup_nfo_metadata(media_path, self.cfg)
        self.assertIsNotNone(nfo)
        self.assertEqual(nfo["studio"], "@alice_dev")
        self.assertEqual(nfo["tags"], ["作者/@alice_dev", "来源/X"])
        self.assertIn("测试推文\n第二行", nfo["plot"])
        self.assertIn("https://x.com/alice_dev/status/2125190250104312173", nfo["plot"])
        self.assertIn("420", nfo["plot"])

        # Missing file returns None
        self.assertIsNone(x_likes.lookup_nfo_metadata(self.root / "missing.mp4", self.cfg))

        # list_tweets search
        listed = x_likes.list_tweets(self.cfg, limit=10, offset=0, q="alice")
        self.assertEqual(listed["total"], 1)
        self.assertEqual(listed["items"][0]["tweet_id"], "2125190250104312173")
        self.assertEqual(x_likes.list_tweets(self.cfg, q="nomatch")["total"], 0)

        # CSV export (UTF-8 BOM)
        csv_text = x_likes.export_tweets_csv(self.cfg)
        self.assertTrue(csv_text.startswith("\ufeff"))
        reader = list(csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff"))))
        self.assertEqual(len(reader), 2)
        self.assertEqual(list(reader[0].keys()), x_likes.CSV_FIELDNAMES)
        self.assertEqual(reader[0]["推文ID"], "2125190250104312173")
        self.assertEqual(reader[0]["推文文字"], "测试推文 第二行")


class XLikesSyncTestCase(unittest.TestCase):
    def setUp(self):
        x_likes.reset()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = x_likes.XLikesConfig()
        self.cfg.enable = True
        self.cfg.data_dir = str(self.root / "data")
        self.cfg.download_dir = str(self.root / "downloads")
        self.cfg.cookies_file = str(self.root / "cookies.txt")
        Path(self.cfg.download_dir).mkdir(parents=True, exist_ok=True)
        x_likes.save_cookies_from_tokens("tok", "ct0", self.cfg)

    def tearDown(self):
        x_likes.reset()
        self.tmp.cleanup()

    def _wait_idle(self, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            st = x_likes.get_sync_status(self.cfg)
            if not st["running"]:
                return st
            time.sleep(0.05)
        self.fail("Sync job did not finish in time")

    def test_two_stage_sync_triggers_on_downloaded_with_metadata(self):
        downloaded = []
        auth_errors = []
        x_likes.configure(
            self.cfg,
            on_downloaded=lambda p, title, cap: downloaded.append((p, title, cap)),
            on_auth_error=lambda detail: auth_errors.append(detail),
        )

        media_file = Path(self.cfg.download_dir) / "20261201_alice_dev_测试推文_2125190250104312173_1.mp4"
        media_file.write_bytes(b"fake mp4 data")
        dump_json = json.dumps(_make_dump_entries())

        popen_calls = []

        def fake_popen(cmd, **kwargs):
            popen_calls.append(cmd)
            if "--dump-json" in cmd:
                return _FakePopen(stdout_lines=[dump_json], stderr_lines=[], returncode=0)
            return _FakePopen(
                stdout_lines=[
                    "# skipped_existing.mp4\n",
                    f"{media_file}\n",
                    f"{media_file}\n",  # duplicate line should only notify once
                ],
                stderr_lines=[],
                returncode=0,
            )

        fake_gd = {"available": True, "version": "1.32.21", "command": ["gallery-dl"]}
        with mock.patch.object(x_likes, "get_gallery_dl_info", return_value=fake_gd), mock.patch(
            "subprocess.Popen", side_effect=fake_popen
        ):
            res = x_likes.start_sync({"max_posts": 10, "video_only": True, "scan_first": True})
            self.assertTrue(res["ok"])
            self.assertTrue(res["started"])
            st = self._wait_idle()

        self.assertEqual(len(popen_calls), 2)
        self.assertEqual(st["phase"], "done")
        self.assertEqual(st["scanned_posts"], 1)
        self.assertEqual(st["expected_files"], 1)
        self.assertEqual(st["downloaded"], 1)
        self.assertEqual(st["skipped"], 1)
        self.assertEqual(auth_errors, [])
        self.assertEqual(
            downloaded,
            [(str(media_file), "@alice_dev", "测试推文\n第二行")],
        )

    def test_sync_401_triggers_on_auth_error(self):
        auth_errors = []
        x_likes.configure(
            self.cfg,
            on_auth_error=lambda detail: auth_errors.append(detail),
        )
        fake_gd = {"available": True, "version": "1.32.21", "command": ["gallery-dl"]}
        with mock.patch.object(x_likes, "get_gallery_dl_info", return_value=fake_gd), mock.patch(
            "subprocess.Popen",
            return_value=_FakePopen(
                stdout_lines=[],
                stderr_lines=["twitter: [error] 401 Unauthorized\n"],
                returncode=4,
            ),
        ):
            res = x_likes.start_sync({"scan_first": True})
            self.assertTrue(res["ok"])
            st = self._wait_idle()

        self.assertEqual(st["phase"], "error")
        self.assertTrue(st["auth_error"])
        self.assertEqual(len(auth_errors), 1)
        self.assertIn("401", auth_errors[0])

    def test_stop_sync_terminates_active_process(self):
        x_likes.configure(self.cfg)
        block = threading.Event()
        fake_proc = _FakePopen(stdout_lines=[], stderr_lines=[], returncode=0, block_event=block)
        fake_gd = {"available": True, "version": "1.32.21", "command": ["gallery-dl"]}

        with mock.patch.object(x_likes, "get_gallery_dl_info", return_value=fake_gd), mock.patch(
            "subprocess.Popen", return_value=fake_proc
        ):
            res = x_likes.start_sync({"scan_first": False})
            self.assertTrue(res["ok"])
            time.sleep(0.15)
            stop_res = x_likes.stop_sync()
            self.assertTrue(stop_res["ok"])
            self.assertTrue(stop_res["stopped"])
            st = self._wait_idle()

        self.assertTrue(fake_proc.terminated)
        self.assertEqual(st["phase"], "stopped")

    def test_start_sync_rejects_missing_cookies_or_gallery_dl(self):
        empty_cfg = x_likes.XLikesConfig()
        empty_cfg.data_dir = str(self.root / "data2")
        empty_cfg.download_dir = str(self.root / "downloads")
        empty_cfg.cookies_file = str(self.root / "nonexistent.txt")
        res = x_likes.start_sync(config=empty_cfg)
        self.assertFalse(res["ok"])
        self.assertFalse(res["started"])

        with mock.patch.object(
            x_likes,
            "get_gallery_dl_info",
            return_value={"available": False, "version": "", "command": []},
        ):
            res2 = x_likes.start_sync(config=self.cfg)
            self.assertFalse(res2["ok"])
            self.assertFalse(res2["started"])

    def test_filename_with_forbidden_does_not_trigger_auth_error(self):
        downloaded = []
        auth_errors = []
        x_likes.configure(
            self.cfg,
            on_downloaded=lambda p, title, cap: downloaded.append((p, title, cap)),
            on_auth_error=lambda detail: auth_errors.append(detail),
        )
        media_file = (
            Path(self.cfg.download_dir)
            / "20261201_alice_forbidden_401_2125190250104312173_1.mp4"
        )
        media_file.write_bytes(b"mp4")
        fake_gd = {"available": True, "version": "1.32.21", "command": ["gallery-dl"]}
        with mock.patch.object(x_likes, "get_gallery_dl_info", return_value=fake_gd), mock.patch(
            "subprocess.Popen",
            return_value=_FakePopen(stdout_lines=[f"{media_file}\n"], stderr_lines=[], returncode=0),
        ):
            res = x_likes.start_sync({"scan_first": False})
            self.assertTrue(res["ok"])
            st = self._wait_idle()

        self.assertEqual(st["phase"], "done")
        self.assertFalse(st["auth_error"])
        self.assertEqual(auth_errors, [])
        self.assertEqual(len(downloaded), 1)
        self.assertEqual(downloaded[0][1], "@alice")

    def test_scheduler_triggers_when_due(self):
        self.cfg.auto_sync_enable = True
        self.cfg.auto_sync_interval_minutes = 5
        self.cfg.auto_sync_max_posts = 42
        x_likes.configure(self.cfg)
        triggered = []

        def fake_start(opts, config=None):
            triggered.append(opts)
            return {"ok": True, "started": True}

        with mock.patch.object(x_likes, "start_sync", side_effect=fake_start):
            x_likes.start_scheduler(poll_seconds=0.05)
            deadline = time.monotonic() + 2.0
            while not triggered and time.monotonic() < deadline:
                time.sleep(0.05)
            x_likes.stop_scheduler()

        self.assertTrue(triggered)
        self.assertEqual(triggered[0]["max_posts"], 42)
        self.assertTrue(triggered[0]["scan_first"])


if __name__ == "__main__":
    unittest.main()
