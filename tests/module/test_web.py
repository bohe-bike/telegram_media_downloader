"""Tests for React SPA hosting, auth status, logout, and download state routes."""
import os
import tempfile
import time
import unittest

from module import download_stat, organizer, web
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
            finally:
                organizer.configure(original_config)
                organizer.reset()
