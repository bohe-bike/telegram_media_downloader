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

    def tearDown(self):
        self.flask_app.config["LOGIN_DISABLED"] = self.original_login_disabled
        web.web_login_users = self.original_users
        download_stat.set_download_state(self.original_download_state)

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
