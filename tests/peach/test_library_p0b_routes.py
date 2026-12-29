#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Peach 库内整理工作台 P0-B 服务层、路由层与回滚依赖拦截单元测试。"""

from __future__ import annotations

import csv
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = str(Path(__file__).resolve().parents[2])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from module.peach.classifier import ANIMATION, INBOX, SCRAPABLE, SOCIAL
from module.peach.config import PeachConfig
from module.peach.inbox import anonymous_item_id
from module.peach.routes import (
    ACTION_BOOL_FIELDS,
    HAS_FLASK,
    SCAN_ACTION_METHODS,
    dispatch_scan_action,
    peach_bp,
    register_auth_checker,
    validate_action_body,
)
from module.peach.service import PeachService, PreviewChanged
from module.peach.transfer import ScanProgress

if HAS_FLASK:
    from flask import Flask


def _touch(path: Path, data: bytes = b"video-data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _make_service(lib_root: Path, data_dir: Path) -> PeachService:
    cfg = PeachConfig(
        enable=True,
        library_root=str(lib_root),
        data_dir=str(data_dir),
    )
    return PeachService(cfg)


class _FakeLibraryExecService:
    def __init__(self) -> None:
        self.task_lock = threading.Lock()
        self.calls: list[tuple[str, dict, object]] = []
        self.start_scan_return: tuple[str | None, bool] = ("lib-exec-task-1", False)

    def execute_library(self, body: dict, progress=None) -> dict:
        self.calls.append(("execute_library", dict(body), progress))
        return {"mode": "EXECUTE", "origin": "library", "preview_id": body.get("preview_id", ""), "moved": 1}

    def start_scan(self, kind: str, action, body: dict) -> tuple[str | None, bool]:
        self.calls.append(("start_scan", {"kind": kind, "action": action.__name__, "body": dict(body)}, None))
        return self.start_scan_return


class LibraryP0BDispatchTests(unittest.TestCase):
    def test_scan_action_registered_and_bool_fields(self) -> None:
        self.assertEqual(SCAN_ACTION_METHODS.get("library-execute"), "execute_library")
        self.assertIn("exclude_copy", ACTION_BOOL_FIELDS)
        self.assertIn("confirm_scope", ACTION_BOOL_FIELDS)

    def test_validate_action_body_strict_bools(self) -> None:
        self.assertEqual(
            validate_action_body({"exclude_copy": True, "confirm_scope": False}),
            {"exclude_copy": True, "confirm_scope": False},
        )
        for field in ("exclude_copy", "confirm_scope"):
            for bad in (1, 0, "true", "false", None, []):
                with self.subTest(field=field, bad=bad):
                    with self.assertRaises(ValueError):
                        validate_action_body({field: bad})

    def test_dispatch_library_execute_sync_background_and_busy(self) -> None:
        svc = _FakeLibraryExecService()
        payload, code = dispatch_scan_action(
            svc,
            "library-execute",
            {"preview_id": "library-abc", "execute": True, "confirm_scope": True},
        )
        self.assertEqual(code, 200)
        self.assertEqual(payload["origin"], "library")
        self.assertEqual(svc.calls[0][0], "execute_library")
        self.assertIsInstance(svc.calls[0][2], ScanProgress)

        svc_bg = _FakeLibraryExecService()
        payload_bg, code_bg = dispatch_scan_action(
            svc_bg,
            "library-execute",
            {"preview_id": "library-abc", "background": True, "execute": True},
        )
        self.assertEqual(code_bg, 202)
        self.assertEqual(payload_bg, {"task_id": "lib-exec-task-1", "reused": False})
        self.assertEqual(svc_bg.calls[0][1]["kind"], "library-execute")
        self.assertEqual(svc_bg.calls[0][1]["action"], "execute_library")

        svc_busy = _FakeLibraryExecService()
        svc_busy.start_scan_return = (None, False)
        _, code_busy = dispatch_scan_action(
            svc_busy,
            "library-execute",
            {"preview_id": "library-abc", "background": True},
        )
        self.assertEqual(code_busy, 409)


class LibraryP0BServiceTests(unittest.TestCase):
    def _seed_and_scan(self, base: Path) -> tuple[PeachService, Path, Path, dict[str, Path]]:
        lib = base / "PeachVault"
        data_dir = base / "data"
        files = {
            "c1": _touch(lib / SCRAPABLE / "糖心合集" / "clip_01.mp4", b"clip-01-bytes"),
            "c1_nfo": _touch(lib / SCRAPABLE / "糖心合集" / "clip_01.nfo", b"<movie><title>c1</title></movie>"),
            "c2": _touch(lib / SCRAPABLE / "糖心合集" / "clip_02.mp4", b"clip-02-bytes"),
            "mmd": _touch(lib / ANIMATION / "MMD" / "mmd_01.mp4", b"mmd-01-bytes"),
            "inbox": _touch(lib / INBOX / "pending.mp4", b"inbox-bytes"),
        }
        svc = _make_service(lib, data_dir)
        svc.scan_library({"force_full": True}, ScanProgress())
        return svc, lib, data_dir, files

    def test_preview_library_validations_and_override_only_passthrough(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc, _, _, _ = self._seed_and_scan(Path(tmp))
            all_items = svc.get_library_items(offset=0, limit=20)["items"]
            by_name = {it["filename"]: it["item_id"] for it in all_items}
            version = svc.get_library_batches()["version"]

            # 1) 参数校验
            with self.assertRaises(ValueError):
                svc.preview_library({"view": "bad_view"})
            with self.assertRaises(ValueError):
                svc.preview_library({"conflict_policy": "overwrite"})
            with self.assertRaises(ValueError):
                svc.preview_library({"allow_conflicts": "yes"})
            with self.assertRaises(ValueError):
                svc.preview_library({"exclude_copy": 1})

            # 2) 空选区拒绝
            with self.assertRaisesRegex(ValueError, "请先选择要调整的影片"):
                svc.preview_library({"view": "dir"})

            # 3) 选中后无全局确认且存在未覆盖条目 -> 拒绝
            draft = svc.save_library_draft({"selected_items": [by_name["clip_01.mp4"], by_name["clip_02.mp4"]]})["draft"]
            rev = draft["revision"]
            with self.assertRaisesRegex(ValueError, "确认本批整理去向"):
                svc.preview_library({"view": "dir"})

            # 4) version / revision 过期 -> PreviewChanged
            with self.assertRaises(PreviewChanged):
                svc.preview_library({"version": version + 99})
            with self.assertRaises(PreviewChanged):
                svc.preview_library({"revision": rev + 5})

            # 5) 部分覆盖但仍有未覆盖条目且全局未确认 -> 仍拒绝
            svc.save_library_draft({
                "item_overrides": {
                    by_name["clip_01.mp4"]: {"category": SOCIAL, "mode": "keep_collection", "source": "糖心"},
                },
            })
            with self.assertRaisesRegex(ValueError, "确认本批整理去向"):
                svc.preview_library({"view": "dir"})

            # 6) 所有选中条目均含合法 override -> 无需全局 target_choice 也放行预览
            svc.save_library_draft({
                "item_overrides": {
                    by_name["clip_01.mp4"]: {"category": SOCIAL, "mode": "keep_collection", "source": "糖心"},
                    by_name["clip_02.mp4"]: {"category": SOCIAL, "mode": "keep_collection", "source": "糖心"},
                },
            })
            pv = svc.preview_library({"view": "dir", "conflict_policy": "skip", "exclude_copy": True})
            self.assertTrue(pv["preview_id"].startswith("library-"))
            self.assertEqual(pv["version"], version)
            self.assertFalse(pv["needs_target_confirm"])
            self.assertFalse(pv["target_choice"]["confirmed"])
            self.assertEqual(pv["planned_video_count"], 2)

            rows = svc.get_library_preview_items(pv["preview_id"], offset=0, limit=50)
            self.assertTrue(rows["found"])
            self.assertFalse(rows["stale"])
            self.assertGreaterEqual(rows["total"], 2)

            # 未知 preview_id 报错
            with self.assertRaises(ValueError):
                svc.get_library_preview_items("library-does-not-exist")

    def test_execute_library_guards_scope_confirm_idempotency_and_tamper_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc, lib, _, files = self._seed_and_scan(Path(tmp))
            all_items = svc.get_library_items(offset=0, limit=20)["items"]
            by_name = {it["filename"]: it["item_id"] for it in all_items}

            # 缺少 preview_id
            with self.assertRaisesRegex(ValueError, "先生成库内整理移动预览"):
                svc.execute_library({})

            # 选中 clip_01 与 clip_02，确认去向 02_素人_社媒
            svc.save_library_draft({
                "selected_items": [by_name["clip_01.mp4"], by_name["clip_02.mp4"]],
                "target_choice": {"category": SOCIAL, "mode": "keep_collection", "source": "糖心"},
            })
            pv = svc.preview_library({"view": "dir"})
            pid = pv["preview_id"]

            # 预览不存在 / 过期
            with self.assertRaises(PreviewChanged):
                svc.execute_library({"preview_id": "library-other"})

            # 范围二次确认门禁（在 claim_library_execution 之前拦截）
            orig_get_preview = svc.task_store.get_preview

            def _with_scope_confirm(slot: str, include_items: bool = False):
                res = orig_get_preview(slot, include_items=include_items)
                if slot == "library" and res is not None:
                    res = dict(res)
                    summary = dict(res.get("summary") or {})
                    summary["requires_scope_confirm"] = True
                    res["summary"] = summary
                return res

            with patch.object(svc.task_store, "get_preview", side_effect=_with_scope_confirm):
                with self.assertRaisesRegex(ValueError, "额外确认操作范围"):
                    svc.execute_library({"preview_id": pid})
                with self.assertRaisesRegex(ValueError, "额外确认操作范围"):
                    svc.execute_library({"preview_id": pid, "confirm_scope": "yes"})
            self.assertIsNone(svc.task_store.get_library_execution(pid))

            # 草稿变更 -> PreviewChanged
            svc.save_library_draft({"excluded_items": [by_name["mmd_01.mp4"]]})
            with self.assertRaises(PreviewChanged):
                svc.execute_library({"preview_id": pid})

            # 重新预览并篡改文件/旁车后再执行：
            # - clip_01 执行前新增旁车字幕 -> 整组跳过
            # - clip_02 内容与大小变化 -> 身份不符跳过
            pv2 = svc.preview_library({"view": "dir"})
            pid2 = pv2["preview_id"]
            _touch(lib / SCRAPABLE / "糖心合集" / "clip_01.srt", b"new-sub")
            files["c2"].write_bytes(b"clip-02-tampered-bytes-longer")
            res_skip = svc.execute_library({"preview_id": pid2}, ScanProgress(), task_id="lib-skip-1")
            self.assertEqual(res_skip["moved"], 0)
            self.assertEqual(res_skip["skipped_groups"], 2)
            self.assertTrue(files["c1"].exists())
            self.assertTrue(files["c2"].exists())

            # 再次提交同一 preview_id -> 幂等返回 already_executed
            res_dup = svc.execute_library({"preview_id": pid2}, ScanProgress(), task_id="lib-skip-2")
            self.assertTrue(res_dup["already_executed"])
            self.assertEqual(res_dup["status"], "completed")

            # 重新扫描后执行正常移动 -> 验证 undo_log_name、draft confirmed 重置与 needs_rescan
            svc.scan_library({"force_full": True}, ScanProgress())
            items_fresh = {it["filename"]: it["item_id"] for it in svc.get_library_items(offset=0, limit=20)["items"]}
            svc.save_library_draft({
                "selected_items": [items_fresh["clip_01.mp4"]],
                "target_choice": {"category": SOCIAL, "mode": "keep_collection", "source": "糖心"},
            })
            pv3 = svc.preview_library({"view": "dir"})
            res_ok = svc.execute_library({"preview_id": pv3["preview_id"]}, ScanProgress(), task_id="lib-ok-1")
            self.assertEqual(res_ok["origin"], "library")
            self.assertEqual(res_ok["succeeded_groups"], 1)
            self.assertGreaterEqual(res_ok["moved"], 2)  # video + nfo + srt
            self.assertTrue(res_ok["undo_log_name"].startswith("undo_log_codes_"))
            self.assertTrue(res_ok["library_refreshed"])
            self.assertFalse(res_ok["needs_rescan"])
            self.assertIn(SCRAPABLE, res_ok["affected_categories"])
            self.assertIn(SOCIAL, res_ok["affected_categories"])
            self.assertFalse(files["c1"].exists())
            # 无需手动重新扫描，库内清单总数仍保持完整且 c1 已更新到 02
            after_items = svc.get_library_items(offset=0, limit=20)["items"]
            self.assertEqual(len(after_items), 3)
            c1_after = next(it for it in after_items if it["filename"] == "clip_01.mp4")
            self.assertEqual(c1_after["category"], SOCIAL)

            # 成功后重置 target_choice.confirmed = False
            after_draft = svc.get_library_groups()["draft"]
            self.assertFalse(after_draft["target_choice"]["confirmed"])
            self.assertTrue(after_draft["needs_target_confirm"])

            # 重复执行返回 already_executed
            again = svc.execute_library({"preview_id": pv3["preview_id"]}, ScanProgress(), task_id="lib-ok-2")
            self.assertTrue(again["already_executed"])
            self.assertEqual(again["result"]["undo_log_name"], res_ok["undo_log_name"])

    def test_make_scope_key_distinguishes_library_execute_preview_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            svc = _make_service(base / "PeachVault", base / "data")
            k1 = svc.make_scope_key("library-execute", {"preview_id": "library-1"})
            k2 = svc.make_scope_key("library-execute", {"preview_id": "library-2"})
            self.assertNotEqual(k1, k2)

    def test_run_undo_log_blocked_by_dependent_batches_preserves_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc, lib, data_dir, _ = self._seed_and_scan(Path(tmp))
            log_path = data_dir / "undo_log_codes_20260101_000001_000001.csv"
            with log_path.open("w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(["current_path", "original_path", "dst_dev", "dst_ino", "dst_size", "dst_mtime_ns"])
                writer.writerow([
                    str(lib / SOCIAL / "x" / "clip_01.mp4"),
                    str(lib / SCRAPABLE / "糖心合集" / "clip_01.mp4"),
                    "1", "2", "10", "100",
                ])
            svc.latest_preview_path.parent.mkdir(parents=True, exist_ok=True)
            svc.latest_preview_path.write_text("{}", encoding="utf-8")

            deps = [{
                "batch_name": "undo_log_codes_20260101_000002_000002.csv",
                "origin": "library",
                "count": 2,
                "sample_paths": ["02_素人_社媒/x/clip_01.mp4"],
            }]
            with patch("module.peach.service.find_undo_dependent_batches", return_value=deps), \
                    patch("module.peach.service.run_undo") as mock_undo:
                res = svc.run_undo_log(log_path.name)

            self.assertEqual(res["restored"], 0)
            self.assertEqual(res["failed"], 2)
            self.assertEqual(res["blocked_by"], ["undo_log_codes_20260101_000002_000002.csv"])
            self.assertEqual(res["blocked_by_details"], deps)
            self.assertTrue(res["errors"])
            self.assertIn("请先撤回", res["errors"][0])
            self.assertTrue(svc.latest_preview_path.exists())
            mock_undo.assert_not_called()

    def test_run_undo_log_library_batch_reopens_decisions_and_flags_rescan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc, lib, data_dir, files = self._seed_and_scan(Path(tmp))
            orig_rel = f"{SCRAPABLE}/糖心合集/clip_01.mp4"
            cur_rel = f"{SOCIAL}/糖心/糖心合集/clip_01.mp4"
            orig_id = anonymous_item_id(orig_rel)
            cur_id = anonymous_item_id(cur_rel)
            orig_p = files["c1"]
            cur_p = lib / cur_rel

            # 写入一条库内批次 undo CSV
            log_path = data_dir / "undo_log_codes_20260101_000003_000003.csv"
            with log_path.open("w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(["current_path", "original_path", "dst_dev", "dst_ino", "dst_size", "dst_mtime_ns"])
                writer.writerow([str(cur_p), str(orig_p), "1", "2", "10", "100"])

            # 在 orig_id 上记录一条复查决定
            svc.task_store.set_library_review_decision(
                orig_id, "keep", dev="1", ino="2", size=10, mtime_ns=100, note="旧决定"
            )
            self.assertIn(orig_id, svc.task_store.get_library_review_decisions())

            before_st = {"status": "ready", "origin": "library", "completed": False, "restored_rows": []}
            after_st = {"status": "completed", "origin": "library", "completed": True, "restored_rows": ["0"]}
            with patch("module.peach.service.find_undo_dependent_batches", return_value=[]), \
                    patch("module.peach.service.read_undo_batch_status", side_effect=[before_st, after_st]), \
                    patch("module.peach.service.run_undo", return_value=(1, 0, [])), \
                    patch("module.peach.service.rescan_library_dirs", side_effect=RuntimeError("mock rescan fail")), \
                    patch.object(svc.task_store, "delete_library_review_decisions", wraps=svc.task_store.delete_library_review_decisions) as mock_del, \
                    patch.object(svc.task_store, "remove_library_items") as mock_rm, \
                    patch.object(svc.task_store, "set_library_needs_rescan") as mock_rescan:
                res = svc.run_undo_log(log_path.name)

            self.assertEqual(res["restored"], 1)
            self.assertTrue(res.get("library_needs_rescan"))
            self.assertFalse(res.get("library_refreshed", False))
            called_ids = set(mock_del.call_args.args[0])
            self.assertIn(orig_id, called_ids)
            self.assertIn(cur_id, called_ids)
            mock_rm.assert_called_once_with([cur_id])
            mock_rescan.assert_called_once_with(True)

    def test_library_manual_code_and_confirm_no_code_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc, lib, _, _ = self._seed_and_scan(Path(tmp))
            by_name = {it["filename"]: it["item_id"] for it in svc.get_library_items(offset=0, limit=20)["items"]}
            c1_id = by_name["clip_01.mp4"]
            c2_id = by_name["clip_02.mp4"]
            mmd_id = by_name["mmd_01.mp4"]

            # 1) 批量 target_choice 不得保留 manual_code / confirm_no_code，防止绕过拦截
            saved_global = svc.save_library_draft({
                "selected_items": [c1_id, c2_id, mmd_id],
                "target_choice": {
                    "category": SCRAPABLE,
                    "mode": "direct",
                    "manual_code": "MIDA-849",
                    "confirm_no_code": True,
                },
            })
            self.assertNotIn("manual_code", saved_global["draft"]["target_choice"])
            self.assertNotIn("confirm_no_code", saved_global["draft"]["target_choice"])
            pv_block = svc.preview_library({"view": "dir", "allow_conflicts": True})
            self.assertEqual(pv_block["planned_video_count"], 0)
            self.assertEqual(pv_block["missing_code_01_count"], 3)

            # 2) 非法字符与非布尔 confirm_no_code 必须拒绝
            with self.assertRaises(ValueError):
                svc.save_library_draft({
                    "item_overrides": {c1_id: {"category": SCRAPABLE, "manual_code": "../evil"}},
                })
            with self.assertRaises(ValueError):
                svc.save_library_draft({
                    "item_overrides": {c2_id: {"category": SCRAPABLE, "confirm_no_code": "yes"}},
                })

            # 3) 逐片覆盖保留 manual_code 与 confirm_no_code，并生成正确番号目录与 detected_code
            saved_ov = svc.save_library_draft({
                "item_overrides": {
                    c1_id: {"category": SCRAPABLE, "mode": "keep_collection", "manual_code": "MIDA-849"},
                    c2_id: {"category": SCRAPABLE, "mode": "direct", "confirm_no_code": True},
                },
            })
            ov_map = saved_ov["draft"]["item_overrides"]
            self.assertEqual(ov_map[c1_id]["manual_code"], "MIDA-849")
            self.assertTrue(ov_map[c2_id]["confirm_no_code"])

            pv_ok = svc.preview_library({"view": "dir"})
            self.assertEqual(pv_ok["planned_video_count"], 2)
            self.assertEqual(pv_ok["missing_code_01_count"], 1)
            self.assertEqual(pv_ok["review_video_count"], 1)
            row_by_id = {r["item_id"]: r for r in pv_ok["items"]}
            self.assertEqual(row_by_id[c1_id]["dst_rel"], f"{SCRAPABLE}/MIDA-849/clip_01.mp4")
            self.assertEqual(row_by_id[c1_id]["category"], SCRAPABLE)
            self.assertEqual(row_by_id[mmd_id]["category"], SCRAPABLE)
            locked = svc.task_store.get_preview("library", include_items=True)
            locked_by_id = {e["item_id"]: e for e in (locked or {}).get("items", [])}
            self.assertEqual(locked_by_id[c1_id]["detected_code"], "MIDA-849")

    def test_execute_and_undo_keep_library_total_count_intact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            for idx in range(5):
                _touch(lib / SCRAPABLE / "batch5" / f"f_{idx}.mp4", f"f-{idx}".encode())
            svc = _make_service(lib, data_dir)
            svc.scan_library({"force_full": True}, ScanProgress())
            items = svc.get_library_items(offset=0, limit=20)["items"]
            self.assertEqual(len(items), 5)

            sel3 = [it["item_id"] for it in items[:3]]
            svc.save_library_draft({
                "selected_items": sel3,
                "target_choice": {"category": SOCIAL, "mode": "keep_collection", "source": "糖心"},
            })
            pv = svc.preview_library({"view": "dir"})
            res_exec = svc.execute_library({"preview_id": pv["preview_id"]}, ScanProgress(), task_id="keep-5-exec")
            self.assertEqual(res_exec["succeeded_groups"], 3)
            self.assertTrue(res_exec["library_refreshed"])
            self.assertFalse(res_exec["needs_rescan"])
            # 不手动扫描，直接查清单应仍为 5 部（3 部在 02，2 部在 01）
            after_exec = svc.get_library_groups()
            self.assertEqual(after_exec["counts"]["total"], 5)
            self.assertEqual(after_exec["counts"]["in_01"], 2)
            self.assertEqual(after_exec["counts"]["in_02"], 3)

            # 回滚该批次后无需手动扫描，总数仍为 5 且全部回到 01
            undo_res = svc.run_undo_log(res_exec["undo_log_name"])
            self.assertEqual(undo_res["restored"], 3)
            self.assertTrue(undo_res["library_refreshed"])
            self.assertFalse(undo_res.get("library_needs_rescan", False))
            after_undo = svc.get_library_groups()
            self.assertEqual(after_undo["counts"]["total"], 5)
            self.assertEqual(after_undo["counts"]["in_01"], 5)
            self.assertEqual(after_undo["counts"]["in_02"], 0)

    def test_inbox_manual_code_syncs_library_and_excludes_review_01_and_undo_syncs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            inbox_file = _touch(lib / INBOX / "pending_pack" / "mystery.mp4", b"mida-849-bytes")
            svc = _make_service(lib, data_dir)

            # 1) 待整理扫描并人工确认番号 MIDA-849 -> 归入 01_可刮削影视/MIDA-849/
            svc.scan_inbox({}, ScanProgress())
            inbox_items = svc.get_inbox_items(offset=0, limit=10)["items"]
            self.assertEqual(len(inbox_items), 1)
            iid = inbox_items[0]["item_id"]
            svc.save_inbox_draft({
                "selected_items": [iid],
                "target_choice": {"category": SCRAPABLE, "mode": "keep_collection"},
                "item_overrides": {
                    iid: {"category": SCRAPABLE, "mode": "keep_collection", "manual_code": "MIDA-849"},
                },
            })
            pv = svc.preview_inbox({"view": "dir"})
            exec_res = svc.execute_inbox({"preview_id": pv["preview_id"]}, ScanProgress(), task_id="inbox-mida-1")
            self.assertEqual(exec_res["succeeded_groups"], 1)
            self.assertTrue(exec_res["library_refreshed"])
            self.assertFalse(inbox_file.exists())
            moved_dst = lib / SCRAPABLE / "MIDA-849" / "mystery.mp4"
            self.assertTrue(moved_dst.exists())

            # 2) 不手动调用 scan_library，库内清单立即可见且排除在 review_01 误归档复查之外
            all_lib = svc.get_library_items(offset=0, limit=10)
            self.assertEqual(all_lib["total"], 1)
            mida_row = all_lib["items"][0]
            self.assertEqual(mida_row["code_status"], "manual")
            self.assertEqual(mida_row["detected_code"], "MIDA-849")
            self.assertFalse(mida_row["is_suspicious_01"])
            rev01 = svc.get_library_items(preset="review_01", offset=0, limit=10)
            self.assertEqual(rev01["total"], 0)
            self.assertEqual(svc.get_library_groups(preset="review_01")["counts"]["suspicious_01"], 0)
            self.assertEqual(svc.get_library_groups(preset="review_01")["counts"]["manual_other_01"], 1)

            # 3) 回滚该待整理批次后无需手动扫描，库内清单总数归零且文件回到 04
            undo_res = svc.run_undo_log(exec_res["undo_log_name"])
            self.assertEqual(undo_res["restored"], 1)
            self.assertTrue(undo_res.get("library_refreshed"))
            self.assertTrue(inbox_file.exists())
            self.assertFalse(moved_dst.exists())
            self.assertEqual(svc.get_library_items(offset=0, limit=10)["total"], 0)


@unittest.skipUnless(HAS_FLASK, "Flask not installed")
class LibraryP0BBlueprintRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.lib = base / "PeachVault"
        self.data_dir = base / "data"
        self.video = _touch(self.lib / SCRAPABLE / "糖心合集" / "demo.mp4", b"fake-mp4")
        self.svc = _make_service(self.lib, self.data_dir)
        self.svc.scan_library({"force_full": True}, ScanProgress())
        self.app = Flask(__name__)
        self.app.config["TESTING"] = True
        self.app.register_blueprint(peach_bp)
        self.client = self.app.test_client()
        self._authed = True
        register_auth_checker(lambda: self._authed)
        self._svc_patch = patch("module.peach.routes.get_service", return_value=self.svc)
        self._svc_patch.start()

    def tearDown(self) -> None:
        self._svc_patch.stop()
        register_auth_checker(None)
        self._tmp.cleanup()

    def test_preview_items_execute_and_undo_routes(self) -> None:
        # 未登录拦截
        self._authed = False
        self.assertEqual(self.client.post("/api/peach/library/preview", json={}).status_code, 401)
        self.assertEqual(self.client.post("/api/peach/library/execute", json={}).status_code, 401)
        self._authed = True

        # 异源 Origin 拦截
        bad_origin = self.client.post(
            "/api/peach/library/preview",
            data=json.dumps({}),
            content_type="application/json",
            headers={"Origin": "http://evil.example"},
        )
        self.assertEqual(bad_origin.status_code, 403)

        # 非法 preview_id 格式校验
        self.assertEqual(self.client.get("/api/peach/library/previews/inbox-123/items").status_code, 400)
        self.assertEqual(self.client.get("/api/peach/library/previews/library-bad!id/items").status_code, 400)
        self.assertEqual(self.client.get(f"/api/peach/library/previews/library-{'a' * 80}/items").status_code, 400)

        # execute 缺少 preview_id -> 400
        self.assertEqual(self.client.post("/api/peach/library/execute", json={}).status_code, 400)

        # 正常 preview -> items -> execute -> 重复 execute 幂等 200
        item_id = self.svc.get_library_items(offset=0, limit=10)["items"][0]["item_id"]
        self.svc.save_library_draft({
            "selected_items": [item_id],
            "target_choice": {"category": SOCIAL, "mode": "keep_collection", "source": "糖心"},
        })
        r_pv = self.client.post("/api/peach/library/preview", json={"view": "dir", "exclude_copy": False})
        self.assertEqual(r_pv.status_code, 200)
        self.assertEqual(r_pv.headers.get("Cache-Control"), "no-store")
        pid = r_pv.get_json()["preview_id"]
        self.assertTrue(pid.startswith("library-"))

        r_items = self.client.get(f"/api/peach/library/previews/{pid}/items?offset=0&limit=50")
        self.assertEqual(r_items.status_code, 200)
        self.assertEqual(r_items.headers.get("Cache-Control"), "no-store")
        self.assertEqual(r_items.get_json()["total"], 1)

        # 幂等分支：running -> 202，failed -> 409
        with patch.object(self.svc.task_store, "get_library_execution", return_value={"status": "running", "task_id": "t-run"}):
            r_run = self.client.post("/api/peach/library/execute", json={"preview_id": pid})
            self.assertEqual(r_run.status_code, 202)
            self.assertTrue(r_run.get_json()["reused"])

        with patch.object(self.svc.task_store, "get_library_execution", return_value={"status": "failed", "task_id": "t-fail"}):
            r_fail = self.client.post("/api/peach/library/execute", json={"preview_id": pid})
            self.assertEqual(r_fail.status_code, 409)
            self.assertTrue(r_fail.get_json()["already_executed"])

        # confirm_scope 类型错误 -> 400
        self.assertEqual(
            self.client.post("/api/peach/library/execute", json={"preview_id": pid, "confirm_scope": "yes"}).status_code,
            400,
        )

        # 正常执行 -> 200，再次执行 -> 幂等 200
        r_exec = self.client.post("/api/peach/library/execute", json={"preview_id": pid})
        self.assertEqual(r_exec.status_code, 200)
        exec_json = r_exec.get_json()
        self.assertEqual(exec_json["origin"], "library")
        self.assertEqual(exec_json["succeeded_groups"], 1)

        r_exec_dup = self.client.post("/api/peach/library/execute", json={"preview_id": pid})
        self.assertEqual(r_exec_dup.status_code, 200)
        self.assertTrue(r_exec_dup.get_json()["already_executed"])

        # /undo 被依赖批次阻断 -> HTTP 409
        blocked_res = {
            "restored": 0,
            "failed": 1,
            "status": "ready",
            "blocked_by": ["undo_log_codes_next.csv"],
            "blocked_by_details": [{"batch_name": "undo_log_codes_next.csv", "origin": "library", "count": 1, "sample_paths": []}],
            "errors": ["无法直接整批回滚"],
        }
        with patch.object(self.svc, "run_undo_log", return_value=blocked_res):
            r_undo = self.client.post("/api/peach/undo", json={"log_name": exec_json["undo_log_name"]})
            self.assertEqual(r_undo.status_code, 409)
            self.assertEqual(r_undo.get_json()["blocked_by"], ["undo_log_codes_next.csv"])


if __name__ == "__main__":
    unittest.main()
