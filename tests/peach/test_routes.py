#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Peach Flask Blueprint 路由与纯 Python 校验/分发辅助函数单元测试。"""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = str(Path(__file__).resolve().parents[2])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from module.peach.config import PeachConfig
from module.peach.routes import (
    ACTION_BOOL_FIELDS,
    HAS_FLASK,
    MAX_JSON_BYTES,
    dispatch_scan_action,
    parse_json_body,
    parse_pagination_args,
    peach_bp,
    register_auth_checker,
    validate_action_body,
    validate_origin,
)
from module.peach.service import PeachService, PreviewChanged
from module.peach.transfer import ScanProgress

if HAS_FLASK:
    from flask import Flask


class _FakeService:
    """最小化的假服务对象，用于测试 dispatch_scan_action。"""

    def __init__(self) -> None:
        self.task_lock = threading.Lock()
        self.calls: list[tuple[str, dict, object]] = []
        self.start_scan_return: tuple[str | None, bool] = ("task-123", False)
        self.raise_on_action: Exception | None = None

    def _record(self, name: str, body: dict, progress=None) -> dict:
        self.calls.append((name, dict(body), progress))
        if self.raise_on_action is not None:
            raise self.raise_on_action
        return {"ok": True, "action": name, "execute": bool(body.get("execute", False))}

    def organize(self, body: dict, progress=None) -> dict:
        return self._record("organize", body, progress)

    def clean_media(self, body: dict, progress=None) -> dict:
        return self._record("cleanup", body, progress)

    def clean_tags(self, body: dict, progress=None) -> dict:
        return self._record("clean-tags", body, progress)

    def check_maintenance(self, body: dict, progress=None) -> dict:
        return self._record("maintenance", body, progress)

    def start_scan(self, kind: str, action, body: dict) -> tuple[str | None, bool]:
        self.calls.append(("start_scan", {"kind": kind, "action": action.__name__, "body": body}, None))
        return self.start_scan_return


class RouteHelpersTests(unittest.TestCase):
    def test_validate_action_body_accepts_empty_and_strict_bools(self):
        self.assertEqual(validate_action_body({}), {})
        payload = {field: idx % 2 == 0 for idx, field in enumerate(ACTION_BOOL_FIELDS)}
        payload["selected_sources"] = ["3D"]
        payload["mode"] = "duplicate"
        payload["background"] = True
        self.assertIs(validate_action_body(payload), payload)

    def test_validate_action_body_rejects_non_dict(self):
        for bad in (None, [], "{}", 123, True):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    validate_action_body(bad)

    def test_validate_action_body_rejects_non_bool_fields(self):
        for field in ACTION_BOOL_FIELDS:
            for bad in (1, 0, "true", "false", None, []):
                with self.subTest(field=field, bad=bad):
                    with self.assertRaises(ValueError):
                        validate_action_body({field: bad})

    def test_validate_origin(self):
        self.assertTrue(validate_origin(None, "127.0.0.1:8080"))
        self.assertTrue(validate_origin("", "127.0.0.1:8080"))
        self.assertTrue(validate_origin("http://127.0.0.1:8080", "127.0.0.1:8080"))
        self.assertTrue(validate_origin("https://LOCALHOST:5000", "localhost:5000"))
        self.assertTrue(validate_origin("http://[::1]:5000", "[::1]:5000"))
        self.assertFalse(validate_origin("http://evil.example", "127.0.0.1:8080"))
        self.assertFalse(validate_origin("http://127.0.0.1:9090", "127.0.0.1:8080"))
        self.assertFalse(validate_origin("null", "127.0.0.1:8080"))
        self.assertFalse(validate_origin("http://127.0.0.1:8080", ""))

    def test_parse_pagination_args(self):
        self.assertEqual(parse_pagination_args(None, None), (0, 100))
        self.assertEqual(parse_pagination_args("", ""), (0, 100))
        self.assertEqual(parse_pagination_args("20", "50"), (20, 50))
        self.assertEqual(parse_pagination_args("-5", "0"), (0, 1))
        self.assertEqual(parse_pagination_args("10", "9999"), (10, 500))
        for bad_offset, bad_limit in (("abc", "10"), ("0", "1.5"), ("0", "xyz"), (True, "10"), ("0", False)):
            with self.subTest(offset=bad_offset, limit=bad_limit):
                with self.assertRaises(ValueError):
                    parse_pagination_args(bad_offset, bad_limit)

    def test_parse_json_body(self):
        self.assertEqual(parse_json_body(b""), {})
        self.assertEqual(parse_json_body(b'{"execute": true}'), {"execute": True})
        with self.assertRaises(ValueError):
            parse_json_body(b"{}", content_length=MAX_JSON_BYTES + 1)
        with self.assertRaises(ValueError):
            parse_json_body(b"{}", content_length=-1)
        with self.assertRaises(ValueError):
            parse_json_body(b"a" * (MAX_JSON_BYTES + 1))
        for bad in (b"[]", b"123", b'"str"', b"null", b"true", b"{invalid", b"\xff"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    parse_json_body(bad)

    def test_dispatch_scan_action_maintenance_rejects_execute(self):
        svc = _FakeService()
        payload, status = dispatch_scan_action(svc, "maintenance", {"execute": True})
        self.assertEqual(status, 400)
        self.assertIn("error", payload)
        self.assertEqual(svc.calls, [])

    def test_dispatch_scan_action_sync_all_kinds(self):
        for kind in ("organize", "cleanup", "clean-tags", "maintenance"):
            with self.subTest(kind=kind):
                svc = _FakeService()
                payload, status = dispatch_scan_action(svc, kind, {"execute": False})
                self.assertEqual(status, 200)
                self.assertEqual(payload["action"], kind)
                self.assertEqual(len(svc.calls), 1)
                self.assertEqual(svc.calls[0][0], kind)
                self.assertIsInstance(svc.calls[0][2], ScanProgress)
                self.assertFalse(svc.task_lock.locked())

    def test_dispatch_scan_action_background_accept_reuse_and_busy(self):
        svc = _FakeService()
        svc.start_scan_return = ("job-1", False)
        payload, status = dispatch_scan_action(svc, "organize", {"background": True})
        self.assertEqual((payload, status), ({"task_id": "job-1", "reused": False}, 202))
        self.assertEqual(svc.calls[0][1]["action"], "organize")

        svc.start_scan_return = ("job-1", True)
        payload, status = dispatch_scan_action(svc, "cleanup", {"background": True, "mode": "duplicate"})
        self.assertEqual((payload, status), ({"task_id": "job-1", "reused": True}, 202))

        svc.start_scan_return = (None, False)
        payload, status = dispatch_scan_action(svc, "clean-tags", {"background": True})
        self.assertEqual(status, 409)
        self.assertIn("error", payload)

    def test_dispatch_scan_action_non_bool_background_runs_sync(self):
        svc = _FakeService()
        payload, status = dispatch_scan_action(svc, "organize", {"background": "yes"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["action"], "organize")

    def test_dispatch_scan_action_validation_and_error_propagation(self):
        svc = _FakeService()
        with self.assertRaises(ValueError):
            dispatch_scan_action(svc, "unknown", {})
        with self.assertRaises(ValueError):
            dispatch_scan_action(svc, "organize", {"execute": "yes"})
        svc.raise_on_action = PreviewChanged("preview stale")
        with self.assertRaises(PreviewChanged):
            dispatch_scan_action(svc, "organize", {"execute": True})
        self.assertFalse(svc.task_lock.locked())


@unittest.skipUnless(HAS_FLASK, "flask not installed")
class PeachRoutesFlaskTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / "sources" / "3D").mkdir(parents=True)
        (root / "library").mkdir(parents=True)
        (root / "logs").mkdir(parents=True)
        self.service = PeachService(
            PeachConfig(
                enable=True,
                data_dir=str(root / "logs"),
                library_root=str(root / "library"),
                external_sources_dir=str(root / "sources"),
            )
        )
        self.service.ensure_rules_file()

        self.app = Flask(__name__)
        self.app.config["TESTING"] = True
        self.app.register_blueprint(peach_bp)
        self.client = self.app.test_client()

        self.addCleanup(register_auth_checker, None)
        patcher = patch("module.peach.routes.get_service", return_value=self.service)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_auth_and_headers_and_origin(self):
        register_auth_checker(lambda: False)
        resp = self.client.get("/api/peach/status")
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.get_json(), {"error": "请先登录"})
        self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
        self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")

        register_auth_checker(lambda: True)
        resp = self.client.get("/api/peach/status")
        self.assertEqual(resp.status_code, 200)

        self.app.config["LOGIN_DISABLED"] = True
        register_auth_checker(lambda: False)
        resp = self.client.get("/api/peach/status")
        self.assertEqual(resp.status_code, 200)

        resp = self.client.post(
            "/api/peach/workbench/step",
            json={"step": "peach_scrape"},
            headers={"Origin": "http://evil.example"},
        )
        self.assertEqual(resp.status_code, 403)

        resp = self.client.post(
            "/api/peach/workbench/step",
            json={"step": "peach_scrape"},
            headers={"Origin": "http://localhost"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()["ok"])

    def test_get_endpoints_and_error_codes(self):
        self.app.config["LOGIN_DISABLED"] = True
        for path in (
            "/api/peach/workbench",
            "/api/peach/status",
            "/api/peach/storage/probe",
            "/api/peach/tasks",
            "/api/peach/previews/organize/items?offset=0&limit=10&category=all",
            "/api/peach/previews/organize/videos?category=all",
            "/api/peach/organize/latest",
            "/api/peach/maintenance",
            "/api/peach/trash",
            "/api/peach/undo-logs",
            "/api/peach/rules",
        ):
            with self.subTest(path=path):
                resp = self.client.get(path)
                self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
                self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
                self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")

        self.assertEqual(self.client.get("/api/peach/tasks/missing").status_code, 404)
        self.assertEqual(self.client.post("/api/peach/tasks/missing/cancel").status_code, 404)
        self.assertEqual(
            self.client.get("/api/peach/previews/organize/items?offset=bad").status_code,
            400,
        )

        with patch.object(self.service, "active_scan", return_value=object()):
            self.assertEqual(self.client.get("/api/peach/storage/probe").status_code, 409)

    def test_post_endpoints_validation_and_error_mapping(self):
        self.app.config["LOGIN_DISABLED"] = True

        self.assertEqual(
            self.client.post("/api/peach/workbench/step", json={"step": "bad"}).status_code,
            400,
        )
        self.assertEqual(
            self.client.post("/api/peach/maintenance", json={"execute": True}).status_code,
            400,
        )
        self.assertEqual(
            self.client.post("/api/peach/organize", json={"execute": "yes"}).status_code,
            400,
        )
        self.assertEqual(
            self.client.post("/api/peach/organize", data="[]", content_type="application/json").status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/peach/organize",
                data=b"x" * (MAX_JSON_BYTES + 1),
                content_type="application/json",
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post("/api/peach/organize", data="a=1", content_type="text/plain").status_code,
            415,
        )
        self.assertEqual(
            self.client.post("/api/peach/restore", json={"id": "missing"}).status_code,
            400,
        )
        self.assertEqual(
            self.client.post("/api/peach/undo", json={"log_name": "../bad.csv"}).status_code,
            400,
        )
        self.assertEqual(
            self.client.post("/api/peach/rules", json={}).status_code,
            400,
        )

        rules = self.client.get("/api/peach/rules").get_json()
        self.assertEqual(self.client.post("/api/peach/rules", json=rules).status_code, 200)

        with patch.object(self.service, "organize", side_effect=PreviewChanged("changed")):
            resp = self.client.post("/api/peach/organize", json={"execute": True})
            self.assertEqual(resp.status_code, 409)

        with patch.object(self.service, "clean_media", side_effect=sqlite3.OperationalError("db locked")):
            resp = self.client.post("/api/peach/cleanup", json={"mode": "duplicate"})
            self.assertEqual(resp.status_code, 500)

        with patch.object(self.service, "clean_tags", side_effect=OSError("io error")):
            resp = self.client.post("/api/peach/clean-tags", json={"execute": False})
            self.assertEqual(resp.status_code, 500)

        with patch.object(self.service, "start_scan", return_value=("tid-1", False)):
            resp = self.client.post("/api/peach/organize", json={"background": True})
            self.assertEqual(resp.status_code, 202)
            self.assertEqual(json.loads(resp.get_data(as_text=True)), {"task_id": "tid-1", "reused": False})

        with patch.object(self.service, "start_scan", return_value=(None, False)):
            resp = self.client.post("/api/peach/organize", json={"background": True})
            self.assertEqual(resp.status_code, 409)


if __name__ == "__main__":
    unittest.main()
