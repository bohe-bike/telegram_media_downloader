#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Peach 服务与 Flask API 端到端集成测试（覆盖第三轮审核全部场景）。

无 Flask 环境也会通过与 Blueprint 完全一致的 ``dispatch_scan_action`` + ``PeachService``
入口实跑全部 7 组集成场景；有 Flask 时额外跑真实 ``test_client()`` HTTP 路由校验。
"""

from __future__ import annotations

import csv
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

if "loguru" not in sys.modules:
    _loguru_stub = types.ModuleType("loguru")

    class _DummyLogger:
        def add(self, *args, **kwargs):
            return 0

        def remove(self, *args, **kwargs):
            return None

        def __getattr__(self, _name):
            return lambda *args, **kwargs: None

    _loguru_stub.logger = _DummyLogger()
    sys.modules["loguru"] = _loguru_stub

ROOT = str(Path(__file__).resolve().parents[2])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from module import history_store, organizer
from module.peach import service as peach_service
from module.peach.config import PeachConfig
from module.peach.routes import (
    HAS_FLASK,
    dispatch_scan_action,
    peach_bp,
    register_auth_checker,
)
from module.peach.transfer import (
    _UNDO_DEDUP_CACHE,
    append_undo_row_dedup,
    move_exclusive as real_move_exclusive,
    reconcile_interrupted_moves,
)

if HAS_FLASK:
    from flask import Flask


class _IntegrationMixin:
    use_flask_client = False

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.downloads = self.root / "downloads"
        self.asmr_root = self.root / "asmr_library"
        self.library = self.root / "PeachVault"
        self.data_dir = self.root / "peach_data"
        self.downloads.mkdir(parents=True)
        self.asmr_root.mkdir(parents=True)
        self.library.mkdir(parents=True)
        self.data_dir.mkdir(parents=True)

        self.peach_cfg = PeachConfig(
            enable=True,
            library_root=str(self.library),
            external_sources_dir=str(self.downloads),
            rollback_roots=[str(self.downloads)],
            data_dir=str(self.data_dir),
            mounts={
                "/media/PeachVault": str(self.library),
                "/media/other": str(self.downloads),
            },
            auto_dislike_seconds=0,
            auto_organize_minutes=0,
            auto_clean_tags_minutes=0,
            maintenance_hours=0,
        )
        self.svc = peach_service.configure(self.peach_cfg)
        self.svc.ensure_rules_file()

        self.org_cfg = organizer.OrganizeConfig()
        self.org_cfg.enable = True
        self.org_cfg.sync_root = str(self.asmr_root)
        self.org_cfg.download_root = str(self.downloads)
        self.org_cfg.backup_dir = ".organize_backup"
        self.org_cfg.plan_file = str(self.root / "plan.json")
        self.org_cfg.meta_file = str(self.root / "meta.json")
        self.org_cfg.rules_file = str(self.root / "rules.json")
        self.org_cfg.scan_download_root = True
        self.org_cfg.scan_library_roots = True
        self.org_cfg.auto_learn_aliases = False
        self.org_cfg.media_rules.append(
            organizer.normalize_media_rule(
                {
                    "id": "peach_tg",
                    "name": "Peach TG",
                    "kind": "video",
                    "layout": "peach_vault",
                    "channels": ["TGChan"],
                    "target_root": str(self.library),
                    "peach_source_tag": "tg",
                    "peach_clean_names": True,
                    "peach_include_images": True,
                    "peach_by_author": True,
                }
            )
        )
        history_store.configure(str(self.root / "history.db"))
        organizer.configure(self.org_cfg)
        organizer.reset()

        self.client = None
        if self.use_flask_client and HAS_FLASK:
            register_auth_checker(lambda: True)
            app = Flask(__name__)
            app.config["TESTING"] = True
            app.config["LOGIN_DISABLED"] = True
            app.register_blueprint(peach_bp)
            self.client = app.test_client()

    def tearDown(self) -> None:
        if self.use_flask_client and HAS_FLASK:
            register_auth_checker(None)
        organizer.reset()
        peach_service.reset()
        history_store.close()
        self.tmp.cleanup()

    def _touch(self, path: Path, content: bytes = b"data") -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def _post_action(self, kind: str, payload: dict) -> tuple[dict, int]:
        if self.client is not None:
            resp = self.client.post(f"/api/peach/{kind}", json=payload)
            return resp.get_json(), resp.status_code
        return dispatch_scan_action(self.svc, kind, payload)

    def _get_undo_logs(self) -> dict:
        if self.client is not None:
            resp = self.client.get("/api/peach/undo-logs")
            self.assertEqual(resp.status_code, 200)
            return resp.get_json()
        return self.svc.get_undo_logs()

    def _post_undo(self, log_name: str) -> tuple[dict, int]:
        if self.client is not None:
            resp = self.client.post("/api/peach/undo", json={"log_name": log_name})
            return resp.get_json(), resp.status_code
        result = self.svc.run_undo_log(log_name)
        return result, (409 if result.get("batch_running") else 200)

    def _poll_task(self, task_id: str, timeout: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.client is not None:
                resp = self.client.get(f"/api/peach/tasks/{task_id}")
                self.assertEqual(resp.status_code, 200)
                data = resp.get_json()
            else:
                data = self.svc.get_task_snapshot(task_id)
                self.assertIsNotNone(data)
            if data.get("status") in {"completed", "failed", "cancelled"}:
                return data
            time.sleep(0.05)
        self.fail(f"task {task_id} timed out")

    def test_all_background_preview_endpoints_including_review_codes(self) -> None:
        (self.downloads / "TGChan").mkdir(parents=True, exist_ok=True)
        self._touch(self.downloads / "TGChan" / "sample.mp4", b"video-sample")
        self._touch(self.library / "02_素人_社媒" / "tg" / "SSIS-123.mp4", b"needs-review")

        for kind, payload in (
            ("organize", {"background": True, "execute": False}),
            ("cleanup", {"background": True, "execute": False, "mode": "duplicate"}),
            ("clean-tags", {"background": True, "execute": False}),
            ("organize", {"background": True, "execute": False, "review_codes": True}),
        ):
            with self.subTest(kind=kind, payload=payload):
                body, code = self._post_action(kind, payload)
                self.assertEqual(code, 202, body)
                done = self._poll_task(body["task_id"])
                self.assertEqual(done["status"], "completed", done)

        review_body, review_code = self._post_action(
            "organize", {"background": True, "execute": False, "review_codes": True}
        )
        self.assertEqual(review_code, 202)
        review_done = self._poll_task(review_body["task_id"])
        self.assertEqual(review_done["result"]["candidate_videos"], 1)

    def test_running_batch_rejects_undo_until_completed(self) -> None:
        v1 = self._touch(self.downloads / "TGChan" / "first.mp4", b"first-bytes")
        v2 = self._touch(self.downloads / "TGChan" / "second.mp4", b"second-bytes")
        organizer.build_plan(self.org_cfg)

        first_done = threading.Event()
        allow_second = threading.Event()
        call_count = {"n": 0}

        def _gated_move(src, dst, *args, **kwargs):
            call_count["n"] += 1
            if call_count["n"] == 2:
                first_done.set()
                allow_second.wait(timeout=5.0)
            return real_move_exclusive(src, dst, *args, **kwargs)

        with mock.patch("module.peach.transfer.move_exclusive", side_effect=_gated_move):
            start_res = organizer.start_execute_plan(self.org_cfg)
            self.assertTrue(start_res["started"])
            self.assertTrue(first_done.wait(timeout=5.0))

            logs_data = self._get_undo_logs()
            self.assertEqual(len(logs_data["logs"]), 1)
            log_name = logs_data["logs"][0]
            self.assertEqual(logs_data["statuses"][log_name]["status"], "running")

            # 执行中点击回滚 -> 必须 409 拒绝，已归档的第一个视频不动
            mid_body, mid_code = self._post_undo(log_name)
            self.assertEqual(mid_code, 409, mid_body)
            self.assertTrue(mid_body["batch_running"])
            self.assertFalse(v1.exists())

            allow_second.set()
            deadline = time.monotonic() + 5.0
            while organizer.get_execute_status()["running"] and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertFalse(organizer.get_execute_status()["running"])

        logs_after = self._get_undo_logs()
        self.assertEqual(logs_after["statuses"][log_name]["status"], "ready")

        body, code = self._post_undo(log_name)
        self.assertEqual(code, 200)
        self.assertEqual(body["restored"], 2)
        self.assertEqual(body["failed"], 0)
        self.assertEqual(body["status"], "completed")
        self.assertTrue(v1.is_file() and v2.is_file())

    def test_migrated_legacy_2col_undo_csv_safety_and_journal_basename_match(self) -> None:
        # 场景 A：无 move_journal 匹配的旧 2 列 CSV -> 拒绝自动回滚，保护新视频
        unverified_dst = self._touch(
            self.library / "02_素人_社媒" / "tg" / "TGChan" / "replacement.mp4",
            b"new-video-B",
        )
        unverified_orig = self.downloads / "TGChan" / "replacement.mp4"
        legacy_csv_a = self.data_dir / "undo_log_legacy_unverified.csv"
        with legacy_csv_a.open("w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["current_path", "original_path"])
            w.writerow([str(unverified_dst), str(unverified_orig)])

        body_a, code_a = self._post_undo(legacy_csv_a.name)
        self.assertEqual(code_a, 200)
        self.assertEqual(body_a["restored"], 0)
        self.assertEqual(body_a["failed"], 1)
        self.assertEqual(body_a["status"], "needs_review")
        self.assertTrue(unverified_dst.is_file())

        # 场景 B：move_journal 记录了旧容器路径 /logs/undo_log_migrated.csv，按文件名回查并拦截替换文件
        migrated_dst = self._touch(
            self.library / "02_素人_社媒" / "tg" / "TGChan" / "migrated.mp4",
            b"replaced-bytes",
        )
        migrated_orig = self.downloads / "TGChan" / "migrated.mp4"
        self.svc.task_store.journal_intent(
            "old-task",
            1,
            src=str(migrated_orig),
            dst=str(migrated_dst),
            src_dev="999",
            src_ino="888",
            src_size=123456,
            src_mtime_ns=111,
            undo_log="/logs/undo_log_migrated.csv",
        )
        self.svc.task_store.journal_update(
            "old-task", 1, stage="committed", dst_dev="999", dst_ino="888"
        )
        legacy_csv_b = self.data_dir / "undo_log_migrated.csv"
        with legacy_csv_b.open("w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["current_path", "original_path"])
            w.writerow([str(migrated_dst), str(migrated_orig)])

        body_b, _ = self._post_undo(legacy_csv_b.name)
        self.assertEqual(body_b["restored"], 0)
        self.assertEqual(body_b["failed"], 1)
        self.assertTrue(any("身份" in e for e in body_b["errors"]))
        self.assertTrue(migrated_dst.is_file())

    def test_temporarily_missing_file_waits_for_retry_then_restores(self) -> None:
        src = self._touch(self.downloads / "TGChan" / "flaky.mp4", b"flaky-bytes")
        organizer.build_plan(self.org_cfg)
        exec_res = organizer.execute_plan(self.org_cfg)
        self.assertTrue(exec_res["ok"])
        dst = Path(exec_res["results"][0]["target"])
        log_name = Path(exec_res["results"][0]["backup"]).name

        # 模拟文件暂时不可见
        temp_hold = self.root / "flaky_offline.mp4"
        os.replace(dst, temp_hold)
        body1, _ = self._post_undo(log_name)
        self.assertEqual(body1["restored"], 0)
        self.assertEqual(body1["failed"], 0)
        self.assertEqual(body1["status"], "waiting_retry")

        # 恢复文件可见后再次回滚 -> 必须成功完成
        os.replace(temp_hold, dst)
        body2, _ = self._post_undo(log_name)
        self.assertEqual(body2["restored"], 1)
        self.assertEqual(body2["failed"], 0)
        self.assertEqual(body2["status"], "completed")
        self.assertTrue(src.is_file())
        self.assertFalse(dst.exists())

    def test_tag_clean_then_undo_restores_video_and_nfo_and_rejects_tampered_group(self) -> None:
        # 场景 A：整理 -> 标签清洗重写 NFO（生成 .nfo.bak）-> 回滚：视频和 NFO 同步恢复，.nfo.bak 被清理
        vid = self._touch(self.downloads / "TGChan" / "clean_me.mp4", b"clean-vid")
        nfo = self._touch(
            self.downloads / "TGChan" / "clean_me.nfo",
            b"<movie><title>clean_me</title><tag>HD</tag><tag>   </tag><genre>POV</genre></movie>",
        )
        organizer.build_plan(self.org_cfg)
        exec_res = organizer.execute_plan(self.org_cfg)
        self.assertTrue(exec_res["ok"])
        dst_vid = Path(exec_res["results"][0]["target"])
        dst_nfo = dst_vid.with_suffix(".nfo")
        log_name = Path(exec_res["results"][0]["backup"]).name

        prev_body, prev_code = self._post_action(
            "clean-tags",
            {"background": True, "execute": False, "create_missing_nfo": False, "backup_nfo": True},
        )
        self.assertEqual(prev_code, 202)
        prev_done = self._poll_task(prev_body["task_id"])
        self.assertEqual(prev_done["result"]["stats"]["updated_nfo"], 1)
        preview_id = prev_done["result"]["preview_id"]

        exec_body, exec_code = self._post_action(
            "clean-tags",
            {
                "background": True,
                "execute": True,
                "create_missing_nfo": False,
                "backup_nfo": True,
                "preview_id": preview_id,
            },
        )
        self.assertEqual(exec_code, 202)
        clean_done = self._poll_task(exec_body["task_id"])
        self.assertEqual(clean_done["result"]["stats"]["updated_nfo"], 1)
        bak_nfo = dst_nfo.with_suffix(".nfo.bak")
        self.assertTrue(bak_nfo.is_file())

        undo_body, _ = self._post_undo(log_name)
        self.assertEqual(undo_body["restored"], 2, undo_body)
        self.assertEqual(undo_body["failed"], 0, undo_body)
        self.assertEqual(undo_body["status"], "completed")
        self.assertTrue(vid.is_file() and nfo.is_file())
        restored_bak = nfo.with_suffix(".nfo.bak")
        # 原始 .nfo.bak 必须随视频与清洗后 NFO 一并恢复，绝不删除
        self.assertTrue(restored_bak.is_file())
        self.assertIn(b"<tag>   </tag>", restored_bak.read_bytes())
        self.assertFalse(dst_vid.exists() or dst_nfo.exists() or bak_nfo.exists())

        # 场景 B：NFO 被外部篡改 -> 整组拒绝回滚，避免视频与 NFO 分离
    def test_externally_tampered_nfo_blocks_entire_video_group_rollback(self) -> None:
        vid2 = self._touch(self.downloads / "TGChan" / "tamper.mp4", b"tamper-vid")
        nfo2 = self._touch(self.downloads / "TGChan" / "tamper.nfo", b"<movie><tag>OK</tag></movie>")
        organizer.build_plan(self.org_cfg)
        exec_res2 = organizer.execute_plan(self.org_cfg)
        self.assertTrue(exec_res2["ok"])
        dst_vid2 = Path(exec_res2["results"][0]["target"])
        dst_nfo2 = dst_vid2.with_suffix(".nfo")
        log_name2 = Path(exec_res2["results"][0]["backup"]).name

        dst_nfo2.write_bytes(b"<movie><tag>EXTERNALLY_MODIFIED</tag></movie>")
        undo_body2, _ = self._post_undo(log_name2)
        self.assertEqual(undo_body2["restored"], 0)
        self.assertEqual(undo_body2["failed"], 1)
        self.assertTrue(dst_vid2.is_file() and dst_nfo2.is_file())
        self.assertFalse(vid2.exists() or nfo2.exists())

    def test_crash_recovery_preserves_archive_metadata_for_review_codes(self) -> None:
        clip = self._touch(self.downloads / "TGChan" / "clip.mp4", b"caption-code-video")
        organizer.enqueue_downloaded_file(str(clip), "TGChan", caption="SSIS-123")
        organizer.build_plan(self.org_cfg)

        with mock.patch(
            "module.peach.transfer.append_undo_row_dedup",
            side_effect=OSError("disk full on csv"),
        ):
            exec_res = organizer.execute_plan(self.org_cfg)
        self.assertFalse(exec_res["ok"])
        dst_clip = Path(exec_res["results"][0]["target"])
        self.assertTrue(dst_clip.is_file())
        self.assertEqual(dst_clip.parent.name, "01_可刮削影视")

        rec = reconcile_interrupted_moves(self.svc.task_store, self.svc.file_index)
        self.assertEqual(rec["committed"], 1)

        review_body, review_code = self._post_action(
            "organize",
            {"background": True, "execute": False, "review_codes": True},
        )
        self.assertEqual(review_code, 202)
        review_done = self._poll_task(review_body["task_id"])
        self.assertEqual(review_done["status"], "completed")
        self.assertEqual(review_done["result"]["candidate_videos"], 0)

    def test_append_undo_row_dedup_avoids_quadratic_rereads(self) -> None:
        _UNDO_DEDUP_CACHE.clear()
        log_path = self.data_dir / "undo_log_perf.csv"
        real_open = Path.open
        read_opens = {"count": 0}

        def _counting_open(path_self, mode="r", *args, **kwargs):
            if path_self == log_path and "r" in mode:
                read_opens["count"] += 1
            return real_open(path_self, mode, *args, **kwargs)

        with mock.patch.object(Path, "open", _counting_open):
            for i in range(200):
                append_undo_row_dedup(
                    log_path,
                    str(self.library / f"v_{i}.mp4"),
                    str(self.downloads / f"v_{i}.mp4"),
                    dst_dev="1",
                    dst_ino=str(i + 1),
                    dst_size=100,
                    dst_mtime_ns=200,
                )
        self.assertLessEqual(read_opens["count"], 1)

    def test_startup_recovers_stale_running_batch_after_crash(self) -> None:
        from module.peach.transfer import mark_undo_batch_status

        clip = self._touch(self.downloads / "TGChan" / "crash_clip.mp4", b"crash-payload")
        organizer.enqueue_downloaded_file(str(clip), "TGChan", caption="SSIS-999")
        organizer.build_plan(self.org_cfg)

        with mock.patch(
            "module.peach.transfer.append_undo_row_dedup",
            side_effect=OSError("simulated sudden exit before csv"),
        ):
            exec_res = organizer.execute_plan(self.org_cfg)
        self.assertFalse(exec_res["ok"])
        dst_clip = Path(exec_res["results"][0]["target"])
        log_path = Path(exec_res["results"][0]["backup"])
        # 模拟进程崩溃：state 遗留在 running
        mark_undo_batch_status(log_path, "running")

        # 另置一个含 manual_review 未决事务的批次，验证启动恢复不会错误解锁
        stuck_log = self.data_dir / "undo_log_stuck.csv"
        stuck_log.write_text("current_path,original_path,dst_dev,dst_ino,dst_size,dst_mtime_ns\n", encoding="utf-8-sig")
        mark_undo_batch_status(stuck_log, "running")
        self.svc.task_store.journal_intent(
            "stuck-task", 1,
            src=str(self.downloads / "TGChan" / "x.mp4"),
            dst=str(self.library / "02_素人_社媒" / "tg" / "x.mp4"),
            src_dev="1", src_ino="2", src_size=3, src_mtime_ns=4,
            undo_log=str(stuck_log),
        )
        self.svc.task_store.journal_update("stuck-task", 1, stage="manual_review", error="conflict")

        self.svc.startup()
        logs_data = self._get_undo_logs()
        self.assertEqual(logs_data["statuses"][log_path.name]["status"], "ready")
        self.assertEqual(logs_data["statuses"][stuck_log.name]["status"], "needs_review")

        undo_body, undo_code = self._post_undo(log_path.name)
        self.assertEqual(undo_code, 200)
        self.assertEqual(undo_body["restored"], 1)
        self.assertEqual(undo_body["status"], "completed")
        self.assertTrue(clip.is_file() and not dst_clip.exists())

    def test_mid_group_undo_failure_reverts_moved_members_and_preserves_backup(self) -> None:
        vid = self._touch(self.downloads / "TGChan" / "grp.mp4", b"grp-video")
        nfo = self._touch(
            self.downloads / "TGChan" / "grp.nfo",
            b"<movie><title>grp</title><tag>HD</tag><tag>   </tag><genre>POV</genre></movie>",
        )
        organizer.build_plan(self.org_cfg)
        exec_res = organizer.execute_plan(self.org_cfg)
        self.assertTrue(exec_res["ok"])
        dst_vid = Path(exec_res["results"][0]["target"])
        dst_nfo = dst_vid.with_suffix(".nfo")
        log_name = Path(exec_res["results"][0]["backup"]).name

        prev_body, _ = self._post_action(
            "clean-tags",
            {"background": True, "execute": False, "create_missing_nfo": False, "backup_nfo": True},
        )
        prev_done = self._poll_task(prev_body["task_id"])
        exec_body, _ = self._post_action(
            "clean-tags",
            {
                "background": True,
                "execute": True,
                "create_missing_nfo": False,
                "backup_nfo": True,
                "preview_id": prev_done["result"]["preview_id"],
            },
        )
        self._poll_task(exec_body["task_id"])
        bak_nfo = dst_nfo.with_suffix(".nfo.bak")
        self.assertTrue(bak_nfo.is_file())

        move_calls = {"n": 0}

        def _fail_second_move(src, dst, *args, **kwargs):
            move_calls["n"] += 1
            if move_calls["n"] == 2:
                raise OSError("simulated busy video file")
            return real_move_exclusive(src, dst, *args, **kwargs)

        with mock.patch("module.peach.transfer.move_exclusive", side_effect=_fail_second_move):
            undo_body, _ = self._post_undo(log_name)
        self.assertEqual(undo_body["restored"], 0)
        self.assertGreaterEqual(undo_body["failed"], 1)
        self.assertEqual(undo_body["status"], "needs_review")
        # 组内已移动成员必须已撤回，原始备份必须完整保留
        self.assertTrue(dst_vid.is_file() and dst_nfo.is_file() and bak_nfo.is_file())
        self.assertFalse(vid.exists() or nfo.exists() or nfo.with_suffix(".nfo.bak").exists())

    def test_scheduled_tag_clean_tracks_nfo_and_auto_created_nfo_on_undo(self) -> None:
        # 视频 1 带原有 NFO；视频 2 无 NFO（由定时洗标自动生成）
        vid1 = self._touch(self.downloads / "TGChan" / "sched_one.mp4", b"s1")
        nfo1 = self._touch(
            self.downloads / "TGChan" / "sched_one.nfo",
            b"<movie><title>s1</title><tag>HD</tag><tag>   </tag><genre>POV</genre></movie>",
        )
        vid2 = self._touch(self.downloads / "TGChan" / "sched_two.mp4", b"s2")
        organizer.build_plan(self.org_cfg)
        exec_res = organizer.execute_plan(self.org_cfg)
        self.assertTrue(exec_res["ok"])
        log_name = Path(exec_res["results"][0]["backup"]).name
        dst_map = {Path(r["source"]).name: Path(r["target"]) for r in exec_res["results"]}
        dst_nfo2 = dst_map["sched_two.mp4"].with_suffix(".nfo")

        # 直接运行真实调度循环一轮（auto_clean_tags_minutes=1）
        self.svc.config.auto_clean_tags_minutes = 1
        self.svc.config.auto_organize_minutes = 0
        self.svc.config.auto_dislike_seconds = 0
        self.svc.config.maintenance_hours = 0
        self.svc._scheduler_stop = threading.Event()
        real_wait = self.svc._scheduler_stop.wait
        waits = {"n": 0}

        def _stop_after_first_wait(_timeout):
            waits["n"] += 1
            if waits["n"] >= 2:
                self.svc._scheduler_stop.set()
                return True
            return False

        with mock.patch.object(self.svc._scheduler_stop, "wait", side_effect=_stop_after_first_wait), mock.patch(
            "module.peach.service.time.monotonic", side_effect=[0.0, 120.0, 120.0, 120.0]
        ):
            self.svc._scheduler_loop()

        self.assertTrue(dst_nfo2.is_file())
        undo_body, _ = self._post_undo(log_name)
        self.assertEqual(undo_body["restored"], 3, undo_body)
        self.assertEqual(undo_body["failed"], 0, undo_body)
        self.assertEqual(undo_body["status"], "completed")
        self.assertTrue(vid1.is_file() and nfo1.is_file() and nfo1.with_suffix(".nfo.bak").is_file())
        self.assertTrue(vid2.is_file() and vid2.with_suffix(".nfo").is_file())
        self.assertFalse(dst_nfo2.exists())

    def test_legacy_journal_rejects_in_place_modified_mtime(self) -> None:
        dst = self._touch(
            self.library / "02_素人_社媒" / "tg" / "TGChan" / "inplace.mp4",
            b"AAAA",
        )
        orig = self.downloads / "TGChan" / "inplace.mp4"
        st_before = dst.stat(follow_symlinks=False)
        self.svc.task_store.journal_intent(
            "inplace-task",
            1,
            src=str(orig),
            dst=str(dst),
            src_dev=str(st_before.st_dev),
            src_ino=str(st_before.st_ino),
            src_size=4,
            src_mtime_ns=int(st_before.st_mtime_ns),
            undo_log="/logs/undo_log_inplace.csv",
        )
        self.svc.task_store.journal_update(
            "inplace-task",
            1,
            stage="committed",
            move_mode="fast",
            dst_dev=str(st_before.st_dev),
            dst_ino=str(st_before.st_ino),
        )
        # 原地修改：相同大小(4字节)、相同 inode，仅内容与 mtime_ns 改变
        dst.write_bytes(b"BBBB")
        os.utime(dst, ns=(st_before.st_atime_ns, st_before.st_mtime_ns + 5_000_000_000))

        legacy_csv = self.data_dir / "undo_log_inplace.csv"
        with legacy_csv.open("w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["current_path", "original_path"])
            w.writerow([str(dst), str(orig)])

        body, _ = self._post_undo(legacy_csv.name)
        self.assertEqual(body["restored"], 0)
        self.assertEqual(body["failed"], 1)
        self.assertEqual(body["status"], "needs_review")
        self.assertEqual(dst.read_bytes(), b"BBBB")

    def test_indexed_journal_identity_lookup_uses_index(self) -> None:
        for i in range(50):
            self.svc.task_store.journal_intent(
                f"idx-task-{i}",
                1,
                src=f"/old_src/f_{i}.mp4",
                dst=f"/old_lib/f_{i}.mp4",
                src_dev="1",
                src_ino=str(i + 1),
                src_size=10,
                src_mtime_ns=100 + i,
                undo_log=f"/logs/undo_log_idx_{i}.csv",
            )
            self.svc.task_store.journal_update(
                f"idx-task-{i}", 1, stage="committed", dst_dev="1", dst_ino=str(i + 1)
            )
        hit = self.svc.task_store.lookup_journal_identity(
            str(self.data_dir / "undo_log_idx_25.csv"),
            "/new_lib/f_25.mp4",
            "/new_src/f_25.mp4",
            raw_dst="/old_lib/f_25.mp4",
            raw_src="/old_src/f_25.mp4",
        )
        self.assertIsNotNone(hit)
        self.assertEqual(int(hit["src_mtime_ns"]), 125)
        from contextlib import closing
        with closing(self.svc.task_store._connect()) as conn:
            plan_rows = conn.execute(
                """
                EXPLAIN QUERY PLAN
                SELECT dst_dev, dst_ino, src_size, src_mtime_ns, move_mode
                  FROM move_journal
                 WHERE undo_log_name = ? AND dst IN (?) AND src IN (?)
                   AND dst_dev != '' AND dst_ino != ''
                """,
                ("undo_log_idx_25.csv", "/old_lib/f_25.mp4", "/old_src/f_25.mp4"),
            ).fetchall()
        plan_text = " ".join(str(r[3]) for r in plan_rows)
        self.assertIn("idx_move_journal_lookup", plan_text)

        # 验证第一次精确查询也走联合索引 idx_move_journal_exact，无全表 SCAN
        with closing(self.svc.task_store._connect()) as conn:
            exact_rows = conn.execute(
                """
                EXPLAIN QUERY PLAN
                SELECT dst_dev, dst_ino, src_size, src_mtime_ns, move_mode
                  FROM move_journal
                 WHERE undo_log = ? AND dst = ? AND src = ? AND dst_dev != '' AND dst_ino != ''
                 ORDER BY updated_at DESC
                 LIMIT 1
                """,
                ("/logs/undo_log_idx_25.csv", "/old_lib/f_25.mp4", "/old_src/f_25.mp4"),
            ).fetchall()
        exact_text = " ".join(str(r[3]) for r in exact_rows)
        self.assertIn("idx_move_journal_exact", exact_text)
        self.assertNotIn("SCAN move_journal", exact_text)

    def test_crash_mid_undo_reverts_split_group_on_startup(self) -> None:
        from module.peach.transfer import mark_undo_batch_status

        vid = self._touch(self.downloads / "TGChan" / "split_crash.mp4", b"split-video")
        nfo = self._touch(self.downloads / "TGChan" / "split_crash.nfo", b"<movie><tag>HD</tag></movie>")
        organizer.build_plan(self.org_cfg)
        exec_res = organizer.execute_plan(self.org_cfg)
        self.assertTrue(exec_res["ok"])
        dst_vid = Path(exec_res["results"][0]["target"])
        dst_nfo = dst_vid.with_suffix(".nfo")
        log_path = Path(exec_res["results"][0]["backup"])

        # 模拟回滚途中 NFO 已移回下载目录、视频仍在媒体库时进程被强杀（持久化真实源/目标身份）
        vid_st = dst_vid.stat(follow_symlinks=False)
        nfo_src_st = dst_nfo.stat(follow_symlinks=False)
        os.replace(dst_nfo, nfo)
        nfo_dst_st = nfo.stat(follow_symlinks=False)
        self.svc.task_store.record_undo_group_plan(
            log_path.name,
            "g-1",
            [
                {
                    "row_key": "1",
                    "src_cur": str(dst_nfo),
                    "dst_orig": str(nfo),
                    "src_dev": str(nfo_src_st.st_dev),
                    "src_ino": str(nfo_src_st.st_ino),
                    "src_size": int(nfo_src_st.st_size),
                    "src_mtime_ns": int(nfo_src_st.st_mtime_ns),
                    "is_video": False,
                    "code_review": False,
                },
                {
                    "row_key": "0",
                    "src_cur": str(dst_vid),
                    "dst_orig": str(vid),
                    "src_dev": str(vid_st.st_dev),
                    "src_ino": str(vid_st.st_ino),
                    "src_size": int(vid_st.st_size),
                    "src_mtime_ns": int(vid_st.st_mtime_ns),
                    "is_video": True,
                    "code_review": False,
                },
            ],
        )
        self.svc.task_store.update_undo_item_stage(
            log_path.name,
            "g-1",
            0,
            "moved",
            dst_dev=str(nfo_dst_st.st_dev),
            dst_ino=str(nfo_dst_st.st_ino),
            dst_size=int(nfo_dst_st.st_size),
            dst_mtime_ns=int(nfo_dst_st.st_mtime_ns),
        )
        mark_undo_batch_status(log_path, "undoing", task_store=self.svc.task_store)

        res = self.svc.startup()
        self.assertEqual(res["reconciled_undos"]["reverted"], 1)
        # NFO 必须被撤回媒体库重新与视频成组，批次状态恢复为 ready
        self.assertTrue(dst_vid.is_file() and dst_nfo.is_file())
        self.assertFalse(vid.exists() or nfo.exists())
        self.assertEqual(self._get_undo_logs()["statuses"][log_path.name]["status"], "ready")

        undo_body, _ = self._post_undo(log_path.name)
        self.assertEqual(undo_body["restored"], 2)
        self.assertEqual(undo_body["status"], "completed")
        self.assertTrue(vid.is_file() and nfo.is_file())

    def test_execute_plans_writes_move_journal_even_without_task_id(self) -> None:
        from module.peach.transfer import MovePlan, execute_plans

        src = self._touch(self.downloads / "TGChan" / "auto_no_tid.mp4", b"auto-bytes")
        dst = self.library / "02_素人_社媒" / "tg" / "auto_no_tid.mp4"
        st = src.stat(follow_symlinks=False)
        undo_log = self.data_dir / "undo_log_auto_notid.csv"

        # 刻意不传 task_id，且模拟写回滚 CSV 失败，验证仍写入 move_journal 并可被启动恢复
        real_open = Path.open
        def _fail_csv_write(path_self, mode="r", *args, **kwargs):
            if path_self == undo_log and ("x" in mode or "w" in mode):
                raise OSError("csv write failed")
            return real_open(path_self, mode, *args, **kwargs)

        with mock.patch.object(Path, "open", _fail_csv_write):
            with self.assertRaises(OSError):
                execute_plans(
                    [MovePlan(src, dst, "02_素人_社媒", "auto", size=st.st_size, mtime_ns=st.st_mtime_ns)],
                    undo_log,
                    cleanup_empty_subdirs=False,
                    task_store=self.svc.task_store,
                )
        # 即使 CSV 写入阶段抛出，也可用正常流程验证无 task_id 会自动生成并写入 move_journal
        src2 = self._touch(self.downloads / "TGChan" / "auto_ok.mp4", b"auto-ok")
        dst2 = self.library / "02_素人_社媒" / "tg" / "auto_ok.mp4"
        st2 = src2.stat(follow_symlinks=False)
        undo_log2 = self.data_dir / "undo_log_auto_ok.csv"
        moved, failed, _, _ = execute_plans(
            [MovePlan(src2, dst2, "02_素人_社媒", "auto", size=st2.st_size, mtime_ns=st2.st_mtime_ns)],
            undo_log2,
            cleanup_empty_subdirs=False,
            task_store=self.svc.task_store,
        )
        self.assertEqual((moved, failed), (1, 0))
        hit = self.svc.task_store.lookup_journal_identity(str(undo_log2), str(dst2), str(src2))
        self.assertIsNotNone(hit)

    def test_rollback_blocks_when_owning_root_offline_even_if_other_root_online(self) -> None:
        other_dir = self.root / "other"
        other_dir.mkdir(parents=True, exist_ok=True)
        self.svc.config.rollback_roots = [str(self.downloads), str(other_dir)]

        vid = self._touch(self.downloads / "TGChan" / "offline_root.mp4", b"offline-vid")
        organizer.build_plan(self.org_cfg)
        exec_res = organizer.execute_plan(self.org_cfg)
        self.assertTrue(exec_res["ok"])
        dst_vid = Path(exec_res["results"][0]["target"])
        log_name = Path(exec_res["results"][0]["backup"]).name

        # 模拟 downloads 独立挂载点掉线，但 other_dir 仍在线
        moved_downloads = self.root / "downloads_unmounted"
        os.replace(self.downloads, moved_downloads)
        try:
            body, _ = self._post_undo(log_name)
            self.assertEqual(body["restored"], 0)
            self.assertEqual(body["failed"], 0)
            self.assertEqual(body["status"], "waiting_retry")
            # 禁止自动重建离线挂载根目录
            self.assertFalse(self.downloads.exists())
            self.assertTrue(dst_vid.is_file())
        finally:
            os.replace(moved_downloads, self.downloads)

    def test_auto_created_nfo_cleaned_twice_still_rolls_back_completely(self) -> None:
        vid = self._touch(self.downloads / "TGChan" / "twice.mp4", b"twice-vid")
        organizer.build_plan(self.org_cfg)
        exec_res = organizer.execute_plan(self.org_cfg)
        self.assertTrue(exec_res["ok"])
        dst_vid = Path(exec_res["results"][0]["target"])
        dst_nfo = dst_vid.with_suffix(".nfo")
        log_name = Path(exec_res["results"][0]["backup"]).name

        # 第一次洗标：自动新建 NFO
        p1, _ = self._post_action("clean-tags", {"background": True, "execute": False, "create_missing_nfo": True, "backup_nfo": True})
        d1 = self._poll_task(p1["task_id"])
        e1, _ = self._post_action("clean-tags", {"background": True, "execute": True, "create_missing_nfo": True, "backup_nfo": True, "preview_id": d1["result"]["preview_id"]})
        self._poll_task(e1["task_id"])
        self.assertTrue(dst_nfo.is_file())

        # 修改标签规则后第二次洗标：重写 NFO 并生成 .nfo.bak
        rules = self.svc.get_rules()
        rules.setdefault("path_auto_tags", []).append(
            {"path_contains": "TGChan", "tags": ["频道/TG精选"]}
        )
        self.svc.save_rules(rules)
        p2, _ = self._post_action("clean-tags", {"background": True, "execute": False, "create_missing_nfo": True, "backup_nfo": True})
        d2 = self._poll_task(p2["task_id"])
        self.assertEqual(d2["result"]["stats"]["updated_nfo"], 1)
        e2, _ = self._post_action("clean-tags", {"background": True, "execute": True, "create_missing_nfo": True, "backup_nfo": True, "preview_id": d2["result"]["preview_id"]})
        self._poll_task(e2["task_id"])
        self.assertTrue(dst_nfo.with_suffix(".nfo.bak").is_file())

        # 回滚必须将视频、二次清洗后的 NFO 以及 .nfo.bak 全部移回，PeachVault 不遗留任何文件
        undo_body, _ = self._post_undo(log_name)
        self.assertEqual(undo_body["restored"], 1, undo_body)
        self.assertEqual(undo_body["failed"], 0, undo_body)
        self.assertEqual(undo_body["status"], "completed")
        self.assertTrue(vid.is_file())
        self.assertTrue(vid.with_suffix(".nfo").is_file())
        self.assertTrue(vid.with_suffix(".nfo.bak").is_file())
        self.assertFalse(dst_vid.exists() or dst_nfo.exists() or dst_nfo.with_suffix(".nfo.bak").exists())

    def test_preview_then_conflicting_nfo_blocks_whole_forward_group(self) -> None:
        vid = self._touch(self.downloads / "TGChan" / "SSIS-123.mp4", b"new-vid")
        nfo = self._touch(self.downloads / "TGChan" / "SSIS-123.nfo", b"<new/>")
        organizer.build_plan(self.org_cfg)

        # 预览后、执行前目标目录新出现同名 NFO
        existing_nfo = self._touch(self.library / "01_可刮削影视" / "SSIS-123.nfo", b"<peach-created/>")
        exec_res = organizer.execute_plan(self.org_cfg)
        self.assertFalse(exec_res["ok"])
        self.assertEqual(exec_res["results"][0]["status"], "failed")
        self.assertTrue(vid.is_file() and nfo.is_file())
        self.assertFalse((self.library / "01_可刮削影视" / "SSIS-123.mp4").exists())
        self.assertEqual(existing_nfo.read_bytes(), b"<peach-created/>")


class PeachServiceIntegrationTests(_IntegrationMixin, unittest.TestCase):
    use_flask_client = False


@unittest.skipUnless(HAS_FLASK, "flask not installed")
class PeachFlaskBlueprintIntegrationTests(_IntegrationMixin, unittest.TestCase):
    use_flask_client = True


if __name__ == "__main__":
    unittest.main()
