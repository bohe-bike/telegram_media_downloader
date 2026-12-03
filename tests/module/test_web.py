"""Tests for React SPA hosting, auth status, logout, and download state routes."""
import os
import tempfile
import time
import unittest
from unittest import mock

from module import download_stat, history_store, notifier, organizer, web, web_log
from module.app import TaskNode
from module.download_stat import DownloadState


class WebRoutesTestCase(unittest.TestCase):
    def setUp(self):
        self.flask_app = web.get_flask_app()
        self.original_login_disabled = self.flask_app.config.get("LOGIN_DISABLED")
        self.original_users = dict(web.web_login_users)
        self.original_download_state = download_stat.get_download_state()
        web._reset_login_rate_limit()

    def tearDown(self):
        self.flask_app.config["LOGIN_DISABLED"] = self.original_login_disabled
        web.web_login_users = self.original_users
        download_stat.set_download_state(self.original_download_state)
        web._reset_login_rate_limit()

    def test_root_and_get_login_redirect_to_spa(self):
        with self.flask_app.test_client() as client:
            root_resp = client.get("/")
            self.assertEqual(302, root_resp.status_code)
            self.assertEqual("/app/", root_resp.headers["Location"])

            login_resp = client.get("/login")
            self.assertEqual(302, login_resp.status_code)
            self.assertEqual("/app/", login_resp.headers["Location"])

    def test_spa_routes_and_path_traversal_protection(self):
        with self.flask_app.test_client() as client:
            index_resp = client.get("/app/")
            self.assertEqual(200, index_resp.status_code)
            self.assertIn(b"<div id=\"root\"></div>", index_resp.data)

            history_resp = client.get("/app/organize")
            self.assertEqual(200, history_resp.status_code)
            self.assertIn(b"<div id=\"root\"></div>", history_resp.data)

            traversal_resp = client.get("/app/../../module/web.py")
            self.assertIn(traversal_resp.status_code, (200, 404))
            self.assertNotIn(b"def react_app", traversal_resp.data)

    def test_auth_status_login_and_logout_flow(self):
        self.flask_app.config["LOGIN_DISABLED"] = False
        web.web_login_users = {"root": "secret123"}

        with self.flask_app.test_client() as client:
            before = client.get("/auth_status").get_json()
            self.assertEqual({"login_required": True, "authenticated": False}, before)

            encrypted = web.deAesCrypt.encrypt("secret123")
            login_resp = client.post("/login", data={"password": encrypted})
            self.assertEqual({"code": "1"}, login_resp.get_json())

            authed = client.get("/auth_status").get_json()
            self.assertEqual({"login_required": True, "authenticated": True}, authed)

            logout_resp = client.post("/logout")
            self.assertEqual(200, logout_resp.status_code)
            self.assertEqual({"ok": True}, logout_resp.get_json())

            after = client.get("/auth_status").get_json()
            self.assertEqual({"login_required": True, "authenticated": False}, after)

    def test_auth_status_when_login_disabled(self):
        self.flask_app.config["LOGIN_DISABLED"] = True
        web.web_login_users = {"root": "secret123"}

        with self.flask_app.test_client() as client:
            resp = client.get("/auth_status").get_json()
            self.assertEqual({"login_required": False, "authenticated": True}, resp)

    def test_download_status_and_state_toggle(self):
        self.flask_app.config["LOGIN_DISABLED"] = True
        download_stat.set_download_state(DownloadState.Downloading)

        with self.flask_app.test_client() as client:
            status = client.get("/get_download_status").get_json()
            self.assertEqual("pause", status["download_state"])
            self.assertFalse(status["is_paused"])

            pause_resp = client.post("/set_download_state?state=pause")
            self.assertEqual("continue", pause_resp.get_data(as_text=True))

            paused_status = client.get("/get_download_status").get_json()
            self.assertEqual("continue", paused_status["download_state"])
            self.assertTrue(paused_status["is_paused"])

            resume_resp = client.post("/set_download_state?state=continue")
            self.assertEqual("pause", resume_resp.get_data(as_text=True))

            resumed_status = client.get("/get_download_status").get_json()
            self.assertEqual("pause", resumed_status["download_state"])
            self.assertFalse(resumed_status["is_paused"])

    def test_update_organize_entry_endpoint(self):
        self.flask_app.config["LOGIN_DISABLED"] = True
        original_config = organizer.get_config()
        with tempfile.TemporaryDirectory() as tmp:
            downloads = os.path.join(tmp, "downloads")
            library = os.path.join(tmp, "library")
            os.makedirs(downloads, exist_ok=True)
            os.makedirs(library, exist_ok=True)
            sample = os.path.join(downloads, "mystery.mp4")
            with open(sample, "wb") as fh:
                fh.write(b"video")

            cfg = organizer.OrganizeConfig()
            cfg.enable = True
            cfg.sync_root = library
            cfg.plan_file = os.path.join(tmp, "plan.json")
            cfg.scan_library_roots = False
            cfg.scan_download_root = False
            cfg.auto_learn_aliases = False
            organizer.configure(cfg)
            organizer.reset()
            history_store.configure(os.path.join(tmp, "history.db"))
            organizer.enqueue_downloaded_file(sample)
            try:
                with self.flask_app.test_client() as client:
                    bad = client.post("/update_organize_entry", json={})
                    self.assertEqual(400, bad.status_code)

                    plan = client.get("/get_organize_plan").get_json()
                    entry_id = plan["entries"][0]["id"]

                    resp = client.post(
                        "/update_organize_entry",
                        json={"entry_id": entry_id, "author": "Alice"},
                    )
                    self.assertEqual(200, resp.status_code)
                    payload = resp.get_json()
                    self.assertTrue(payload["ok"])
                    self.assertEqual("Alice", payload["entry"]["author"])
                    self.assertEqual("Alice", payload["plan"]["entries"][0]["author"])

                    # Verify async execute + execute status endpoint
                    exec_resp = client.post(
                        "/execute_organize_plan",
                        json={"async": True, "entry_ids": [payload["entry"]["id"]]},
                    )
                    self.assertEqual(200, exec_resp.status_code)
                    exec_data = exec_resp.get_json()
                    self.assertTrue(exec_data["started"])

                    deadline = time.time() + 5.0
                    st = client.get("/get_organize_execute_status").get_json()
                    while st["job"]["running"] and time.time() < deadline:
                        time.sleep(0.02)
                        st = client.get("/get_organize_execute_status").get_json()

                    self.assertFalse(st["job"]["running"])
                    self.assertEqual(1, st["job"]["done"])
                    self.assertEqual("done", st["plan"]["entries"][0]["status"])

                    # Verify preview endpoint with HTTP Range support
                    preview = client.get(
                        f"/preview_organize_entry/{payload['entry']['id']}",
                        headers={"Range": "bytes=0-2"},
                    )
                    self.assertEqual(206, preview.status_code)
                    self.assertEqual(b"vid", preview.data)
                    preview.close()

                    missing = client.get("/preview_organize_entry/does-not-exist")
                    self.assertEqual(404, missing.status_code)

                    # Verify rules & backups endpoints
                    r_add = client.post(
                        "/save_organize_rule",
                        json={"rule_type": "author_alias", "key": "小A", "value": "Alice"},
                    )
                    self.assertEqual(200, r_add.status_code)
                    self.assertEqual("Alice", client.get("/get_organize_rules").get_json()["author_aliases"]["小A"])

                    r_del = client.post(
                        "/delete_organize_rule",
                        json={"rule_type": "author_alias", "key": "小A"},
                    )
                    self.assertEqual(200, r_del.status_code)

                    b_list = client.get("/get_organize_backups").get_json()
                    self.assertEqual(1, len(b_list["batches"]))
                    batch_id = b_list["batches"][0]["batch_id"]
                    rb_resp = client.post("/rollback_organize_backup", json={"batch_id": batch_id})
                    self.assertEqual(200, rb_resp.status_code)
                    self.assertTrue(rb_resp.get_json()["ok"])
                    cl_resp = client.post("/cleanup_organize_backups", json={"batch_id": batch_id})
                    self.assertEqual(200, cl_resp.status_code)
                    self.assertEqual([], cl_resp.get_json()["backups"]["batches"])
            finally:
                history_store.close()
                organizer.configure(original_config)
                organizer.reset()

    def test_logs_cancel_retry_and_settings_endpoints(self):
        self.flask_app.config["LOGIN_DISABLED"] = True
        original_config = organizer.get_config()
        web_log.clear_logs()
        web_log.append_log("INFO", "cyberpunk-log-test", "test_web")
        retried = []
        web.register_retry_handler(lambda chat, mid: (retried.append((chat, mid)) or True, "requeued"))
        node = TaskNode(chat_id=777, task_id=1)
        download_stat.set_download_task_status(777, 888, node, "downloading", file_name="demo.mp4", total_size=100)
        try:
            with self.flask_app.test_client() as client:
                logs = client.get("/get_logs?q=cyberpunk-log-test").get_json()
                self.assertEqual(1, len(logs["logs"]))
                self.assertEqual(200, client.post("/clear_logs").status_code)
                self.assertEqual([], client.get("/get_logs").get_json()["logs"])

                cancel_resp = client.post("/cancel_download_task", json={"chat": "777", "id": "888"})
                self.assertEqual(200, cancel_resp.status_code)
                self.assertTrue(cancel_resp.get_json()["cancelled"])
                self.assertTrue(download_stat.is_download_cancelled("777", 888))

                retry_resp = client.post(
                    "/retry_download_task",
                    json={"items": [{"chat": "777", "id": "888"}]},
                )
                self.assertEqual(200, retry_resp.status_code)
                self.assertTrue(retry_resp.get_json()["ok"])
                self.assertEqual([("777", 888)], retried)

                settings_before = client.get("/get_settings").get_json()
                self.assertIn("organize", settings_before)
                save_resp = client.post(
                    "/save_settings",
                    json={
                        "organize": {
                            "conflict_policy": "rename",
                            "fallback_move_on_tag_error": True,
                            "remote_mount_mode": True,
                            "verify_target_mode": "size",
                            "mount_sentinel": ".cd2_ready",
                        }
                    },
                )
                self.assertEqual(200, save_resp.status_code)
                saved = save_resp.get_json()["settings"]
                self.assertEqual("rename", saved["organize"]["conflict_policy"])
                self.assertTrue(saved["organize"]["fallback_move_on_tag_error"])
                self.assertTrue(saved["organize"]["remote_mount_mode"])
                self.assertEqual("size", saved["organize"]["verify_target_mode"])
                self.assertEqual(".cd2_ready", saved["organize"]["mount_sentinel"])
        finally:
            web.register_retry_handler(None)
            download_stat.clear_download_cancelled("777", 888)
            with download_stat._download_result_lock:
                download_stat._download_result.clear()
            organizer.configure(original_config)
            organizer.reset()

    def test_analytics_history_and_fingerprint_endpoints(self):
        self.flask_app.config["LOGIN_DISABLED"] = True
        with tempfile.TemporaryDirectory() as tmp:
            history_store.configure(os.path.join(tmp, "history.db"))
            history_store.record_download(
                chat_id=-1001,
                chat_title="测试频道",
                message_id=42,
                filename="Alice - night.mp3",
                file_size=5000,
                file_unique_id="UID_WEB_TEST",
                status="success",
            )
            try:
                with self.flask_app.test_client() as client:
                    analytics = client.get("/get_analytics?days=7").get_json()
                    self.assertEqual(1, analytics["totals"]["success"])
                    self.assertEqual(7, len(analytics["daily"]))

                    hist = client.get("/get_history?type=download&q=night").get_json()
                    self.assertEqual(1, hist["total"])

                    fps = client.get("/get_fingerprints?q=UID_WEB_TEST").get_json()
                    self.assertEqual(1, fps["total"])

                    del_resp = client.post(
                        "/delete_fingerprint",
                        json={"file_unique_id": "UID_WEB_TEST"},
                    )
                    self.assertEqual(200, del_resp.status_code)
                    self.assertEqual(0, client.get("/get_fingerprints").get_json()["total"])
            finally:
                history_store.close()

    def test_create_download_task_and_test_notification_endpoints(self):
        self.flask_app.config["LOGIN_DISABLED"] = True
        original_notify = notifier.get_config()
        dispatched = []
        web.register_create_task_handler(
            lambda p: (dispatched.append(p) or True, "已入队 1 个媒体下载任务", {"queued": 1})
        )
        try:
            with self.flask_app.test_client() as client:
                resp = client.post(
                    "/create_download_task",
                    json={"mode": "links", "links": ["https://t.me/demo/1"]},
                )
                self.assertEqual(200, resp.status_code)
                self.assertTrue(resp.get_json()["ok"])
                self.assertEqual(1, len(dispatched))

                bad = client.post("/create_download_task", json={"mode": "invalid"})
                self.assertEqual(400, bad.status_code)

                with mock.patch.object(notifier, "_post_json") as post_mock:
                    test_resp = client.post(
                        "/test_notification",
                        json={"notify": {"bark_url": "https://api.day.app/demo"}},
                    )
                    self.assertEqual(200, test_resp.status_code)
                    self.assertTrue(test_resp.get_json()["ok"])
                    self.assertEqual(1, post_mock.call_count)
        finally:
            web.register_create_task_handler(None)
            notifier.configure(original_notify)

    def test_channel_subscription_crud_and_sync(self):
        self.flask_app.config["LOGIN_DISABLED"] = True
        orig_app = web._bound_app
        dispatched = []
        web.register_create_task_handler(
            lambda p: (dispatched.append(p) or True, "已触发频道扫描", {"queued": 1})
        )
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.yaml")
            with open(cfg_path, "w", encoding="utf-8") as fh:
                fh.write("api_id: 1\napi_hash: x\nchat: []\n")

            from module.app import Application

            fake_app = Application(cfg_path, os.path.join(tmp, "data.yaml"), "test_app")
            fake_app.config = {"api_id": 1, "api_hash": "x", "chat": []}
            web.bind_app(fake_app)
            try:
                with self.flask_app.test_client() as client:
                    # Initially empty
                    r0 = client.get("/get_channels")
                    self.assertEqual(200, r0.status_code)
                    self.assertEqual(0, r0.get_json()["total"])
                    self.assertTrue(r0.get_json()["can_sync"])

                    # Create a channel
                    r1 = client.post(
                        "/save_channel",
                        json={
                            "chat_id": "-10099887766",
                            "last_read_message_id": 50,
                            "download_filter": "media_type == audio",
                        },
                    )
                    self.assertEqual(200, r1.status_code)
                    d1 = r1.get_json()
                    self.assertTrue(d1["ok"])
                    self.assertTrue(d1["persisted"])
                    self.assertEqual(1, d1["total"])
                    self.assertEqual(-10099887766, d1["channels"][0]["chat_id"])

                    # Trigger single-channel sync (defaults start_id = last_read + 1 = 51)
                    rsync = client.post(
                        "/sync_channel",
                        json={"chat_id": "-10099887766"},
                    )
                    self.assertEqual(200, rsync.status_code)
                    self.assertEqual(1, len(dispatched))
                    self.assertEqual(51, dispatched[0]["start_id"])
                    self.assertEqual("media_type == audio", dispatched[0]["download_filter"])

                    # Update existing channel
                    r2 = client.post(
                        "/save_channel",
                        json={
                            "original_chat_id": "-10099887766",
                            "chat_id": "-10099887766",
                            "last_read_message_id": 100,
                            "download_filter": "",
                        },
                    )
                    self.assertEqual(200, r2.status_code)
                    self.assertEqual(100, r2.get_json()["channels"][0]["last_read_message_id"])

                    # Delete channel
                    r3 = client.post("/delete_channel", json={"chat_id": "-10099887766"})
                    self.assertEqual(200, r3.status_code)
                    self.assertEqual(0, r3.get_json()["total"])
            finally:
                web.register_create_task_handler(None)
                web.bind_app(orig_app)

    def test_media_server_and_auto_organize_endpoints(self):
        from module import media_server

        self.flask_app.config["LOGIN_DISABLED"] = True
        orig_ms = media_server.get_config()
        orig_org = organizer.get_config()
        try:
            with self.flask_app.test_client() as client:
                save_resp = client.post(
                    "/save_settings",
                    json={
                        "organize": {
                            "auto_organize_enable": True,
                            "auto_organize_interval_minutes": 30,
                            "auto_organize_min_confidence": 0.95,
                            "auto_organize_existing_only": True,
                            "auto_backup_cleanup_enable": True,
                            "auto_backup_retention_days": 14,
                        },
                        "media_server": {
                            "enable": True,
                            "refresh_after_organize": True,
                            "emby_url": "http://127.0.0.1:8096",
                            "emby_api_key": "TOPSECRET",
                        },
                    },
                )
                self.assertEqual(200, save_resp.status_code)
                st = save_resp.get_json()["settings"]
                self.assertTrue(st["organize"]["auto_organize_enable"])
                self.assertEqual(30, st["organize"]["auto_organize_interval_minutes"])
                self.assertTrue(st["media_server"]["enable"])
                self.assertTrue(st["media_server"]["has_emby_api_key"])
                self.assertNotIn("emby_api_key", st["media_server"])

                with mock.patch.object(media_server, "_refresh_emby_like") as mock_emby:
                    test_resp = client.post("/test_media_server", json={})
                    self.assertEqual(200, test_resp.status_code)
                    self.assertTrue(test_resp.get_json()["ok"])
                    self.assertEqual(1, mock_emby.call_count)
        finally:
            media_server.configure(orig_ms)
            organizer.configure(orig_org)
            organizer.reset()

    def test_bulk_update_pattern_rule_and_thumbnail_endpoints(self):
        self.flask_app.config["LOGIN_DISABLED"] = True
        orig_org = organizer.get_config()
        with tempfile.TemporaryDirectory() as tmp:
            sync_root = os.path.join(tmp, "library")
            dl_root = os.path.join(tmp, "downloads")
            os.makedirs(sync_root, exist_ok=True)
            os.makedirs(dl_root, exist_ok=True)
            sample = os.path.join(dl_root, "ASMR剧情_测试一.mp4")
            with open(sample, "wb") as fh:
                fh.write(b"fake-video")

            cfg = organizer.OrganizeConfig()
            cfg.enable = True
            cfg.sync_root = sync_root
            cfg.download_root = dl_root
            cfg.plan_file = os.path.join(tmp, "plan.json")
            organizer.configure(cfg)
            organizer.reset()
            organizer.enqueue_downloaded_file(sample)
            plan = organizer.build_plan()
            entry_id = plan["entries"][0]["id"]

            try:
                with self.flask_app.test_client() as client:
                    # Invalid regex rejected with 400
                    bad_rule = client.post(
                        "/save_organize_rule",
                        json={"rule_type": "pattern_rule", "key": "[unclosed", "value": "Alice"},
                    )
                    self.assertEqual(400, bad_rule.status_code)

                    # Bulk assign + save regex pattern rule
                    bulk = client.post(
                        "/bulk_update_organize_entries",
                        json={
                            "entry_ids": [entry_id],
                            "author": "Alice",
                            "save_pattern": "^ASMR剧情",
                        },
                    )
                    self.assertEqual(200, bulk.status_code)
                    bdata = bulk.get_json()
                    self.assertTrue(bdata["ok"])
                    self.assertEqual(1, bdata["updated"])
                    new_id = bdata["plan"]["entries"][0]["id"]

                    # Thumbnail endpoint returns 200 image/jpeg when available, 404 otherwise
                    with mock.patch.object(
                        organizer, "get_entry_thumbnail", return_value=(b"\xff\xd8\xff", "image/jpeg")
                    ):
                        t_ok = client.get(f"/thumbnail_organize_entry/{new_id}?slot=1")
                        self.assertEqual(200, t_ok.status_code)
                        self.assertEqual("image/jpeg", t_ok.mimetype)
                    with mock.patch.object(organizer, "get_entry_thumbnail", return_value=None):
                        t_404 = client.get(f"/thumbnail_organize_entry/{new_id}?slot=0")
                        self.assertEqual(404, t_404.status_code)
            finally:
                organizer.configure(orig_org)
                organizer.reset()

    def test_metube_settings_test_and_add_endpoints(self):
        from module import metube

        self.flask_app.config["LOGIN_DISABLED"] = True
        orig_mt = metube.get_config()
        orig_org = organizer.get_config()
        try:
            with self.flask_app.test_client() as client:
                save_resp = client.post(
                    "/save_settings",
                    json={
                        "organize": {
                            "extra_scan_dirs": ["/app/downloads/metube"],
                            "cleanup_sidecar_info_json": True,
                        },
                        "metube": {
                            "enable": True,
                            "url": "http://metube:8081",
                            "default_format": "mp4",
                            "default_quality": "1080",
                        },
                    },
                )
                self.assertEqual(200, save_resp.status_code)
                st = save_resp.get_json()["settings"]
                self.assertEqual(["/app/downloads/metube"], st["organize"]["extra_scan_dirs"])
                self.assertTrue(st["metube"]["enable"])
                self.assertEqual("http://metube:8081", st["metube"]["url"])

                with mock.patch.object(
                    metube, "check_connection", return_value={"ok": True, "message": "ok", "queue": 0}
                ):
                    t_resp = client.post("/test_metube", json={})
                    self.assertEqual(200, t_resp.status_code)
                    self.assertTrue(t_resp.get_json()["ok"])

                with mock.patch.object(metube, "_post_add", return_value={"status": "ok"}) as post_mock:
                    add_resp = client.post(
                        "/metube_add",
                        json={"urls": ["https://youtu.be/demo1"], "format": "mp3"},
                    )
                    self.assertEqual(200, add_resp.status_code)
                    self.assertTrue(add_resp.get_json()["ok"])
                    self.assertEqual(1, post_mock.call_count)
        finally:
            metube.configure(orig_mt)
            organizer.configure(orig_org)
            organizer.reset()

    def test_login_malformed_ciphertext_rate_limit_and_cookie_flags(self):
        self.assertEqual("Lax", self.flask_app.config.get("SESSION_COOKIE_SAMESITE"))
        self.assertTrue(self.flask_app.config.get("SESSION_COOKIE_HTTPONLY"))
        self.flask_app.config["LOGIN_DISABLED"] = False
        web.web_login_users = {"root": "secret123"}

        with self.flask_app.test_client() as client:
            bad = client.post("/login", data={"password": "not-valid-base64!!!"})
            self.assertEqual(200, bad.status_code)
            self.assertEqual({"code": "0"}, bad.get_json())

            # Exceed 10 total failed attempts -> 429 rate limited
            for _ in range(9):
                resp = client.post("/login", data={"password": "bad"})
                self.assertEqual(200, resp.status_code)
            limited = client.post("/login", data={"password": web.deAesCrypt.encrypt("secret123")})
            self.assertEqual(429, limited.status_code)
            self.assertEqual("0", limited.get_json()["code"])

    def test_nav_counts_and_sync_channel_payload(self):
        from module.app import Application

        self.flask_app.config["LOGIN_DISABLED"] = True
        orig_app = web._bound_app
        orig_handler = web._create_task_handler
        app = Application("", "")
        web.bind_app(app)
        captured = []

        def fake_create(payload):
            captured.append(payload)
            return True, "ok", {}

        web.register_create_task_handler(fake_create)
        try:
            with self.flask_app.test_client() as client:
                save_resp = client.post(
                    "/save_channel",
                    json={"chat_id": "-100999888", "last_read_message_id": 42},
                )
                self.assertEqual(200, save_resp.status_code)
                self.assertTrue(app.chat_download_config[-100999888].need_check)

                nav_resp = client.get("/get_nav_counts")
                self.assertEqual(200, nav_resp.status_code)
                nav = nav_resp.get_json()
                self.assertEqual(1, nav["channels"])
                self.assertIn("results", nav)
                self.assertIn("organize", nav)

                sync_resp = client.post("/sync_channel", json={"chat_id": "-100999888"})
                self.assertEqual(200, sync_resp.status_code)
                self.assertEqual(1, len(captured))
                self.assertEqual("-100999888", captured[0]["target"])
                self.assertEqual("-100999888", captured[0]["chat_id"])
                self.assertEqual(43, captured[0]["start_id"])
        finally:
            web.bind_app(orig_app)
            web.register_create_task_handler(orig_handler)

    def test_disk_guard_archive_and_auto_sync_endpoints(self):
        import zipfile
        from module import archive, disk_guard
        from module.app import Application

        self.flask_app.config["LOGIN_DISABLED"] = True
        orig_app = web._bound_app
        orig_sync_all = web._sync_all_handler
        orig_dg = disk_guard.get_config()
        orig_arc = archive.get_config()
        orig_org = organizer.get_config()

        with tempfile.TemporaryDirectory() as tmp:
            app = Application("", "")
            app.save_path = tmp
            web.bind_app(app)

            org_cfg = organizer.OrganizeConfig()
            org_cfg.download_root = tmp
            organizer.configure(org_cfg)

            zip_path = os.path.join(tmp, "demo.zip")
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("demo.mp3", b"audio")

            sync_calls = []
            web.register_sync_all_handler(
                lambda: (sync_calls.append(1) or True, "已触发同步", {"enabled": True})
            )
            try:
                with self.flask_app.test_client() as client:
                    save_resp = client.post(
                        "/save_settings",
                        json={
                            "general": {
                                "auto_sync_enable": True,
                                "auto_sync_interval_minutes": 30,
                            },
                            "disk_guard": {
                                "enable": True,
                                "min_free_gb": 1.0,
                                "resume_free_gb": 2.0,
                            },
                            "archive": {
                                "enable": True,
                                "passwords": ["pwd1", "pwd2"],
                                "delete_after_extract": False,
                            },
                            "notify": {"on_disk_low": True},
                        },
                    )
                    self.assertEqual(200, save_resp.status_code)
                    st = save_resp.get_json()["settings"]
                    self.assertTrue(st["general"]["auto_sync_enable"])
                    self.assertEqual(30, st["general"]["auto_sync_interval_minutes"])
                    self.assertTrue(st["disk_guard"]["enable"])
                    self.assertEqual(["pwd1", "pwd2"], st["archive"]["passwords"])
                    self.assertTrue(st["notify"]["on_disk_low"])

                    sync_all = client.post("/sync_all_channels")
                    self.assertEqual(200, sync_all.status_code)
                    self.assertEqual(1, len(sync_calls))

                    ext = client.post("/extract_archives_now")
                    self.assertEqual(200, ext.status_code)
                    self.assertEqual(1, ext.get_json()["extracted_media_count"])
            finally:
                web.bind_app(orig_app)
                web.register_sync_all_handler(orig_sync_all)
                disk_guard.configure(orig_dg)
                archive.configure(orig_arc)
                organizer.configure(orig_org)
                organizer.reset()

    def test_save_organize_profiles_endpoint_and_validation(self):
        from module.app import Application

        self.flask_app.config["LOGIN_DISABLED"] = True
        orig_app = web._bound_app
        orig_org = organizer.get_config()

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.yaml")
            with open(cfg_path, "w", encoding="utf-8") as fh:
                fh.write("api_id: 1\napi_hash: x\norganize:\n  enable: true\n")

            folder1 = os.path.join(tmp, "folder1")
            dl_root = os.path.join(tmp, "downloads")
            os.makedirs(folder1, exist_ok=True)
            os.makedirs(os.path.join(dl_root, "频道1"), exist_ok=True)
            vid = os.path.join(dl_root, "频道1", "clip.mp4")
            with open(vid, "wb") as fh:
                fh.write(b"video-data")

            app = Application(cfg_path, os.path.join(tmp, "data.yaml"))
            app.config = {"api_id": 1, "api_hash": "x", "organize": {"enable": True}}
            web.bind_app(app)

            org_cfg = organizer.OrganizeConfig()
            org_cfg.enable = True
            org_cfg.sync_root = os.path.join(tmp, "default_sync")
            os.makedirs(org_cfg.sync_root, exist_ok=True)
            org_cfg.download_root = dl_root
            org_cfg.plan_file = os.path.join(tmp, "plan.json")
            organizer.configure(org_cfg)
            organizer.reset()

            try:
                with self.flask_app.test_client() as client:
                    # Invalid reference: video_rule pointing to an audio rule -> 400
                    bad_resp = client.post(
                        "/save_organize_profiles",
                        json={
                            "media_rules": [
                                {"id": "aud_1", "name": "音频1", "kind": "audio", "layout": "by_author"}
                            ],
                            "channel_profiles": [
                                {
                                    "id": "p1",
                                    "name": "方案1",
                                    "channels": ["频道1"],
                                    "target_root": folder1,
                                    "video_rule": "aud_1",
                                }
                            ],
                        },
                    )
                    self.assertEqual(400, bad_resp.status_code)
                    self.assertFalse(bad_resp.get_json()["ok"])

                    # Valid save persists to config.yaml and immediately rebuilds plan
                    ok_resp = client.post(
                        "/save_organize_profiles",
                        json={
                            "media_rules": [
                                {
                                    "id": "vid_ch",
                                    "name": "私密按频道",
                                    "kind": "video",
                                    "layout": "by_channel",
                                    "sub_dir": "private",
                                }
                            ],
                            "channel_profiles": [
                                {
                                    "id": "p1",
                                    "name": "私密方案",
                                    "channels": ["频道1"],
                                    "target_root": folder1,
                                    "video_rule": "vid_ch",
                                }
                            ],
                        },
                    )
                    self.assertEqual(200, ok_resp.status_code)
                    data = ok_resp.get_json()
                    self.assertTrue(data["ok"])
                    self.assertTrue(data["persisted"])
                    self.assertEqual(1, len(data["rules"]["media_rules"]))
                    self.assertEqual(1, len(data["rules"]["channel_profiles"]))
                    self.assertIn("频道1", data["rules"]["available_channels"])
                    self.assertEqual(
                        os.path.join(folder1, "private", "频道1", "clip.mp4"),
                        data["plan"]["entries"][0]["target"],
                    )

                    # Settings endpoint exposes saved rules & profiles
                    st = client.get("/get_settings").get_json()
                    self.assertEqual("vid_ch", st["organize"]["media_rules"][0]["id"])
                    self.assertEqual("p1", st["organize"]["channel_profiles"][0]["id"])
            finally:
                web.bind_app(orig_app)
                organizer.configure(orig_org)
                organizer.reset()
