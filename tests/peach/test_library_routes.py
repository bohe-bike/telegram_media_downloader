#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Peach 库内整理工作台 P0-A 服务层、路由层与待整理目标确认门禁单元测试。"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = str(Path(__file__).resolve().parents[2])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from module.peach.classifier import ANIMATION, INBOX, SCRAPABLE, SOCIAL
from module.peach.config import PeachConfig
from module.peach.routes import (
    ACTION_BOOL_FIELDS,
    HAS_FLASK,
    SCAN_ACTION_METHODS,
    dispatch_scan_action,
    peach_bp,
    register_auth_checker,
)
from module.peach.service import PeachService, PreviewChanged
from module.peach.transfer import ScanCancelled, ScanProgress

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


class _FakeLibraryService:
    def __init__(self) -> None:
        self.task_lock = threading.Lock()
        self.calls: list[tuple[str, dict, object]] = []
        self.start_scan_return: tuple[str | None, bool] = ("lib-task-1", False)

    def scan_library(self, body: dict, progress=None) -> dict:
        self.calls.append(("scan_library", dict(body), progress))
        return {"cancelled": False, "version": 1, "stats": {"total_videos": 3}, "batch_count": 1, "read_only": True}

    def start_scan(self, kind: str, action, body: dict) -> tuple[str | None, bool]:
        self.calls.append(("start_scan", {"kind": kind, "action": action.__name__, "body": dict(body)}, None))
        return self.start_scan_return


class LibraryDispatchTests(unittest.TestCase):
    def test_scan_action_registered_and_bool_field(self) -> None:
        self.assertEqual(SCAN_ACTION_METHODS.get("library"), "scan_library")
        self.assertIn("force_full", ACTION_BOOL_FIELDS)

    def test_dispatch_library_rejects_execute(self) -> None:
        svc = _FakeLibraryService()
        payload, code = dispatch_scan_action(svc, "library", {"execute": True})
        self.assertEqual(code, 400)
        self.assertIn("error", payload)
        self.assertEqual(svc.calls, [])

    def test_dispatch_library_sync_and_background(self) -> None:
        svc = _FakeLibraryService()
        payload, code = dispatch_scan_action(svc, "library", {"force_full": True})
        self.assertEqual(code, 200)
        self.assertTrue(payload["read_only"])
        self.assertEqual(svc.calls[0][0], "scan_library")
        self.assertIsInstance(svc.calls[0][2], ScanProgress)

        svc_bg = _FakeLibraryService()
        payload_bg, code_bg = dispatch_scan_action(svc_bg, "library", {"background": True, "force_full": False})
        self.assertEqual(code_bg, 202)
        self.assertEqual(payload_bg, {"task_id": "lib-task-1", "reused": False})
        self.assertEqual(svc_bg.calls[0][0], "start_scan")
        self.assertEqual(svc_bg.calls[0][1]["kind"], "library")

        svc_busy = _FakeLibraryService()
        svc_busy.start_scan_return = (None, False)
        _, code_busy = dispatch_scan_action(svc_busy, "library", {"background": True})
        self.assertEqual(code_busy, 409)


class LibraryServiceTests(unittest.TestCase):
    def _seed_library(self, lib: Path) -> dict[str, Path]:
        files = {
            "tx1": _touch(lib / SCRAPABLE / "糖心合集" / "clip_01.mp4", b"tx1-video"),
            "tx2": _touch(lib / SCRAPABLE / "糖心合集" / "clip_02.mp4", b"tx2-video"),
            "mmd": _touch(lib / ANIMATION / "MMD" / "mmd_01.mp4", b"mmd-video"),
            "soc": _touch(lib / SOCIAL / "x" / "@alice" / "post_01.mp4", b"soc-video"),
            "inbox": _touch(lib / INBOX / "pending.mp4", b"inbox-video"),
        }
        return files

    def test_scan_batches_groups_items_and_readonly_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            files = self._seed_library(lib)
            before_bytes = {k: p.read_bytes() for k, p in files.items()}

            svc = _make_service(lib, data_dir)
            prog = ScanProgress()
            scan_res = svc.scan_library({"force_full": True}, prog)
            self.assertFalse(scan_res["cancelled"])
            self.assertTrue(scan_res["read_only"])
            self.assertEqual(scan_res["total"], 4)
            self.assertEqual(prog.bytes_read, 0)

            batches = svc.get_library_batches()
            self.assertTrue(batches["read_only"])
            self.assertEqual(batches["version"], scan_res["version"])
            self.assertIsInstance(batches["batches"], list)

            groups = svc.get_library_groups(view="dir", offset=0, limit=10)
            self.assertEqual(groups["version"], scan_res["version"])
            self.assertTrue(groups["draft"]["needs_target_confirm"])
            self.assertFalse(groups["draft"]["can_undo"])
            self.assertGreaterEqual(len(groups["groups"]), 3)

            items_all = svc.get_library_items(view="dir", offset=0, limit=2)
            self.assertTrue(items_all["read_only"])
            self.assertEqual(items_all["total"], 4)
            self.assertEqual(len(items_all["items"]), 2)
            self.assertIn("selected", items_all["items"][0])
            self.assertIn("excluded", items_all["items"][0])
            self.assertIn("review_decision", items_all["items"][0])
            self.assertIn("review_note", items_all["items"][0])

            # 筛选校验
            with self.assertRaises(ValueError):
                svc.get_library_groups(view="bad_view")
            with self.assertRaises(ValueError):
                svc.get_library_groups(category=INBOX)
            with self.assertRaises(ValueError):
                svc.get_library_items(review_status="unknown_status")

            # 取消扫描抛出 ScanCancelled，保留旧快照
            cancel_ev = threading.Event()
            cancel_ev.set()
            with self.assertRaises(ScanCancelled):
                svc.scan_library({}, ScanProgress(cancel_event=cancel_ev))
            self.assertEqual(svc.get_library_items()["total"], 4)

            # 媒体文件零改动
            for k, p in files.items():
                self.assertEqual(p.read_bytes(), before_bytes[k])

    def test_draft_concurrency_selection_exclusivity_decisions_and_undo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            files = self._seed_library(lib)
            svc = _make_service(lib, data_dir)
            scan_res = svc.scan_library({}, ScanProgress())
            ver = scan_res["version"]

            all_items = svc.get_library_items(offset=0, limit=20)["items"]
            by_name = {it["filename"]: it for it in all_items}
            tx1_id = by_name["clip_01.mp4"]["item_id"]
            tx2_id = by_name["clip_02.mp4"]["item_id"]
            mmd_id = by_name["mmd_01.mp4"]["item_id"]
            soc_id = by_name["post_01.mp4"]["item_id"]

            # 1) 版本冲突与修订号冲突
            with self.assertRaises(PreviewChanged):
                svc.save_library_draft({"version": ver + 99, "action": "clear_selection"})

            # 2) 按分组勾选（仅在 01 内生效）
            g_res = svc.save_library_draft({
                "version": ver,
                "action": "select_group",
                "group_key": by_name["clip_01.mp4"]["group_key"],
                "category": SCRAPABLE,
                "selected": True,
            })
            self.assertTrue(g_res["ok"])
            self.assertEqual(set(g_res["draft"]["selected_items"]), {tx1_id, tx2_id})
            self.assertTrue(g_res["draft"]["can_undo"])
            self.assertTrue(g_res["draft"]["needs_target_confirm"])
            rev1 = g_res["draft"]["revision"]

            groups_after = svc.get_library_groups(view="dir")
            self.assertTrue(groups_after["draft"]["can_undo"])

            # 旧修订号冲突 -> PreviewChanged (subclass of ValueError)
            with self.assertRaises(PreviewChanged):
                svc.save_library_draft({"revision": rev1 + 5, "action": "clear_selection"})

            # 3) 排除与选中互斥
            excl_res = svc.save_library_draft({
                "revision": rev1,
                "excluded_items": [tx1_id],
            })
            self.assertEqual(excl_res["draft"]["selected_items"], [tx2_id])
            self.assertEqual(excl_res["draft"]["excluded_items"], [tx1_id])
            rev2 = excl_res["draft"]["revision"]

            # 再次显式 select_page 选中 tx1_id 会移除 excluded
            page_res = svc.save_library_draft({
                "revision": rev2,
                "action": "select_page",
                "item_ids": [tx1_id, mmd_id],
                "selected": True,
            })
            self.assertEqual(set(page_res["draft"]["selected_items"]), {tx1_id, tx2_id, mmd_id})
            self.assertEqual(page_res["draft"]["excluded_items"], [])

            # select_filtered(selected=False) 仅取消筛选命中的 01
            flt_res = svc.save_library_draft({
                "action": "select_filtered",
                "category": SCRAPABLE,
                "selected": False,
            })
            self.assertEqual(set(flt_res["draft"]["selected_items"]), {mmd_id})

            # select_filtered(selected=True) 不重新拉回已排除项
            svc.save_library_draft({"excluded_items": [tx1_id]})
            flt_add = svc.save_library_draft({
                "action": "select_filtered",
                "category": SCRAPABLE,
                "selected": True,
            })
            self.assertEqual(set(flt_add["draft"]["selected_items"]), {tx2_id, mmd_id})
            self.assertEqual(flt_add["draft"]["excluded_items"], [tx1_id])

            # 4) 目标校验与路径越界拒绝
            with self.assertRaises(ValueError):
                svc.save_library_draft({"target_choice": {"category": INBOX}})
            with self.assertRaises(ValueError):
                svc.save_library_draft({"target_choice": {"category": SOCIAL, "source": "../escape"}})
            with self.assertRaises(ValueError):
                svc.save_library_draft({"target_choice": {"category": SOCIAL, "folder_name": "C:\\evil"}})
            with self.assertRaises(ValueError):
                svc.save_library_draft({"target_choice": {"category": SOCIAL, "mode": "bad_mode"}})
            with self.assertRaises(ValueError):
                svc.save_library_draft({"target_choice": {"category": SOCIAL, "confirmed": "yes"}})
            with self.assertRaises(ValueError):
                svc.save_library_draft({"item_overrides": {mmd_id: {"category": ""}}})

            t_res = svc.save_library_draft({
                "target_choice": {"category": SOCIAL, "mode": "keep_collection", "source": "糖心"},
                "item_overrides": {mmd_id: {"category": ANIMATION, "mode": "keep_collection", "subcategory": "MMD"}},
            })
            self.assertTrue(t_res["draft"]["target_choice"]["confirmed"])
            self.assertFalse(t_res["draft"]["needs_target_confirm"])

            ct_res = svc.save_library_draft({"action": "clear_target"})
            self.assertEqual(ct_res["draft"]["target_choice"]["category"], "")
            self.assertFalse(ct_res["draft"]["target_choice"]["confirmed"])
            self.assertTrue(ct_res["draft"]["needs_target_confirm"])

            # 5) 复查决定 keep/defer 独立持久化并从选区移除，不影响媒体文件
            dec_res = svc.save_library_draft({
                "action": "set_decision",
                "item_ids": [tx2_id],
                "decision": "keep",
                "note": "人工确认可刮削",
            })
            self.assertTrue(dec_res["ok"])
            self.assertEqual(dec_res["updated_count"], 1)
            self.assertNotIn(tx2_id, dec_res["draft"]["selected_items"])
            self.assertEqual(
                svc.task_store.get_library_review_decisions()[tx2_id]["decision"],
                "keep",
            )
            tx2_row = next(
                it for it in svc.get_library_items(offset=0, limit=20)["items"] if it["item_id"] == tx2_id
            )
            self.assertEqual(tx2_row["review_decision"], "keep")
            self.assertEqual(tx2_row["review_note"], "人工确认可刮削")
            self.assertFalse(tx2_row["selected"])

            # undo 撤销草稿选区，但保留独立的复查决定
            u_res = svc.save_library_draft({"action": "undo"})
            self.assertTrue(u_res["undone"])
            self.assertEqual(
                svc.task_store.get_library_review_decisions()[tx2_id]["decision"],
                "keep",
            )
            # 清除复查决定后列表实时刷新
            svc.save_library_draft({"action": "set_decision", "item_ids": [tx2_id], "decision": ""})
            tx2_cleared = next(
                it for it in svc.get_library_items(offset=0, limit=20)["items"] if it["item_id"] == tx2_id
            )
            self.assertEqual(tx2_cleared["review_decision"], "")
            self.assertNotIn(soc_id, u_res["draft"]["selected_items"])

            # clear_selection
            clr = svc.save_library_draft({"action": "clear_selection"})
            self.assertEqual(clr["draft"]["selected_items"], [])
            self.assertEqual(clr["draft"]["selected_groups"], [])

            # 未知动作报错
            with self.assertRaises(ValueError):
                svc.save_library_draft({"action": "execute_now"})

            # 媒体文件仍未被修改
            self.assertTrue(files["tx1"].exists() and files["tx2"].exists())

    def test_video_path_and_thumbnail_methods(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            files = self._seed_library(lib)
            svc = _make_service(lib, data_dir)
            svc.scan_library({}, ScanProgress())
            item = next(
                it for it in svc.get_library_items(offset=0, limit=20)["items"] if it["filename"] == "clip_01.mp4"
            )
            iid = item["item_id"]

            self.assertEqual(svc.get_library_item_video_path(iid), files["tx1"].resolve())
            with self.assertRaises(ValueError):
                svc.get_library_item_video_path("0" * 20)
            self.assertIsNone(svc.get_library_item_thumbnail("0" * 20))

            with patch("module.peach.service.extract_library_thumbnail", return_value=(b"jpeg-bytes", "image/jpeg")) as mock_th:
                thumb = svc.get_library_item_thumbnail(iid, slot=1)
                self.assertEqual(thumb, (b"jpeg-bytes", "image/jpeg"))
                self.assertEqual(mock_th.call_args.kwargs["slot"], 1)
                self.assertEqual(mock_th.call_args.args[1], data_dir / "library_thumbs")


class InboxTargetConfirmGuardTests(unittest.TestCase):
    def test_new_old_empty_and_post_execute_require_target_confirm(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            _touch(lib / INBOX / "pack" / "a.mp4", b"va")
            _touch(lib / INBOX / "pack" / "b.mp4", b"vb")

            svc = _make_service(lib, data_dir)
            svc.scan_inbox({}, ScanProgress())

            # 1) 全新草稿默认 needs_target_confirm=True
            gp = svc.get_inbox_groups()
            self.assertTrue(gp["draft"]["needs_target_confirm"])

            # 仅选分组不传 target_choice：保持 needs_target_confirm=True，preview_inbox 拒绝
            gk = gp["groups"][0]["group_key"]
            saved_no_tc = svc.save_inbox_draft({"selected_groups": [gk]})
            self.assertTrue(saved_no_tc["draft"]["needs_target_confirm"])
            with self.assertRaisesRegex(ValueError, "确认本批整理去向"):
                svc.preview_inbox({"view": "dir"})

            # 2) 模拟升级前遗留的旧草稿（无 confirmed 字段），不清空 selected_items，但必须重新确认去向
            old_draft = svc.task_store.get_inbox_draft()
            old_draft["target_choice"] = {
                "category": SOCIAL,
                "mode": "keep_collection",
                "source": "",
                "subcategory": "",
                "folder_name": "",
            }
            svc.task_store.save_inbox_draft(old_draft)
            gp_old = svc.get_inbox_groups()
            self.assertTrue(gp_old["draft"]["needs_target_confirm"])
            self.assertEqual(gp_old["counts"]["selected"], 2)
            with self.assertRaisesRegex(ValueError, "确认本批整理去向"):
                svc.preview_inbox({"view": "dir"})

            # 3) 显式清空去向 category="" -> confirmed=False, needs_target_confirm=True
            cleared = svc.save_inbox_draft({"target_choice": {"category": ""}})
            self.assertFalse(cleared["draft"]["target_choice"]["confirmed"])
            self.assertTrue(cleared["draft"]["needs_target_confirm"])
            with self.assertRaisesRegex(ValueError, "确认本批整理去向"):
                svc.preview_inbox({"view": "dir"})

            # 4) 显式提交合法 target_choice -> confirmed=True, preview 放行
            items = svc.get_inbox_items(group_key=gk)["items"]
            one_id = items[0]["item_id"]
            confirmed = svc.save_inbox_draft({
                "selected_items": [one_id],
                "target_choice": {"category": SOCIAL, "mode": "keep_collection", "source": "糖心"},
            })
            self.assertTrue(confirmed["draft"]["target_choice"]["confirmed"])
            self.assertFalse(confirmed["draft"]["needs_target_confirm"])
            pv = svc.preview_inbox({"view": "dir"})
            self.assertFalse(pv["needs_target_confirm"])
            self.assertEqual(pv["planned_video_count"], 1)

            # 5) 执行成功 moved > 0 后重置 confirmed=False，避免下一批静默复用去向
            res = svc.execute_inbox({"preview_id": pv["preview_id"]}, ScanProgress(), task_id="guard-exec-1")
            self.assertEqual(res["moved"], 1)
            after_gp = svc.get_inbox_groups()
            self.assertTrue(after_gp["draft"]["needs_target_confirm"])
            self.assertFalse(after_gp["draft"]["target_choice"]["confirmed"])
            with self.assertRaisesRegex(ValueError, "确认本批整理去向"):
                svc.preview_inbox({"view": "dir"})

    def test_no_code_to_01_blocked_unless_per_item_confirmed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            for i in range(3):
                _touch(lib / INBOX / "nocode" / f"clip_{i}.mp4", f"v-{i}".encode())

            svc = _make_service(lib, data_dir)
            svc.scan_inbox({}, ScanProgress())
            items = svc.get_inbox_items(group_key="dir::nocode")["items"]
            all_ids = [it["item_id"] for it in items]

            svc.save_inbox_draft({
                "selected_items": all_ids,
                "target_choice": {"category": SCRAPABLE, "mode": "keep_collection"},
            })
            # 批量选 01 即使开启 allow_conflicts 也必须拦截全部 3 部无番号视频
            pv = svc.preview_inbox({"view": "dir", "allow_conflicts": True})
            self.assertEqual(pv["planned_video_count"], 0)
            self.assertEqual(pv["skipped_video_count"], 3)
            self.assertEqual(pv["missing_code_01_count"], 3)
            self.assertFalse(pv["execution_enabled"])

            # 逐片人工填编号或确认无番号仅放行对应条目，其余仍拦截
            svc.save_inbox_draft({
                "item_overrides": {
                    all_ids[0]: {"category": SCRAPABLE, "mode": "keep_collection", "manual_code": "MIDA-849"},
                    all_ids[1]: {"category": SCRAPABLE, "mode": "keep_collection", "confirm_no_code": True},
                }
            })
            pv2 = svc.preview_inbox({"view": "dir"})
            self.assertEqual(pv2["planned_video_count"], 2)
            self.assertEqual(pv2["skipped_video_count"], 1)
            self.assertEqual(pv2["missing_code_01_count"], 1)
            pv2_by_id = {r["item_id"]: r for r in pv2["items"]}
            self.assertTrue(pv2_by_id[all_ids[0]]["dst_rel"].startswith(f"{SCRAPABLE}/MIDA-849/"))
            locked = svc.task_store.get_preview("inbox", include_items=True)
            locked_by_id = {e["item_id"]: e for e in (locked or {}).get("items", [])}
            self.assertEqual(locked_by_id[all_ids[0]]["detected_code"], "MIDA-849")
            self.assertEqual(locked_by_id[all_ids[0]]["dst_rel"], pv2_by_id[all_ids[0]]["dst_rel"])

    def test_library_review_fixes_held_selection_clear_hidden_note_and_rev0(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            _touch(lib / SCRAPABLE / "A组" / "a1.mp4", b"a1")
            _touch(lib / SCRAPABLE / "A组" / "a2.mp4", b"a2")
            _touch(lib / SCRAPABLE / "A组" / "a3.mp4", b"a3")
            _touch(lib / SOCIAL / "B组" / "b1.mp4", b"b1")

            svc = _make_service(lib, data_dir)
            svc.scan_library({}, ScanProgress())
            all_items = svc.get_library_items(offset=0, limit=20)["items"]
            by_name = {it["filename"]: it["item_id"] for it in all_items}

            # 1) 初始草稿 revision=0：第一个标签页保存后 revision 变为 1，第二个带 revision=0 的请求必须冲突
            svc.save_library_draft({"revision": 0, "selected_items": [by_name["b1.mp4"]]})
            with self.assertRaises(ValueError):
                svc.save_library_draft({"revision": 0, "selected_items": [by_name["a1.mp4"]]})

            # 2) 待复查条目（decision=""）保存备注后持久化，重读不丢失；清空决定+清空备注后删除
            svc.save_library_draft({
                "action": "set_decision",
                "item_ids": [by_name["a1.mp4"]],
                "decision": "",
                "note": "可能是糖心合集",
            })
            refreshed = {it["filename"]: it for it in svc.get_library_items(offset=0, limit=20)["items"]}
            self.assertEqual(refreshed["a1.mp4"]["review_decision"], "")
            self.assertEqual(refreshed["a1.mp4"]["review_note"], "可能是糖心合集")

            # 3) 暂缓 a2 后再对 A组执行 select_filtered / select_group / select_page，a2 不得写入 selected_items
            svc.save_library_draft({"action": "clear_selection"})
            svc.save_library_draft({
                "action": "set_decision",
                "item_ids": [by_name["a2.mp4"]],
                "decision": "defer",
                "note": "稍后核对",
            })
            svc.save_library_draft({"action": "select_filtered", "category": SCRAPABLE, "selected": True})
            raw_draft = svc.task_store.get_library_draft()
            self.assertNotIn(by_name["a2.mp4"], raw_draft["selected_items"])
            self.assertEqual(set(raw_draft["selected_items"]), {by_name["a1.mp4"], by_name["a3.mp4"]})

            # 重新打开 a2 复查后，a2 保持未选中且保留原备注
            svc.save_library_draft({"action": "set_decision", "item_ids": [by_name["a2.mp4"]], "decision": ""})
            after_reopen = {it["filename"]: it for it in svc.get_library_items(offset=0, limit=20)["items"]}
            self.assertFalse(after_reopen["a2.mp4"]["selected"])
            self.assertEqual(after_reopen["a2.mp4"]["review_note"], "稍后核对")

            # 显式清空备注后删除记录
            svc.save_library_draft({"action": "set_decision", "item_ids": [by_name["a2.mp4"]], "decision": "", "note": ""})
            self.assertNotIn(by_name["a2.mp4"], svc.task_store.get_library_review_decisions())

            # 4) clear_hidden_selection 仅清空筛选外（02 B组）选区，保留当前筛选（01 A组）选区
            svc.save_library_draft({"action": "select_page", "item_ids": [by_name["b1.mp4"]], "selected": True})
            gp_01 = svc.get_library_groups(category=SCRAPABLE)
            self.assertEqual(gp_01["counts"]["hidden_selected"], 1)
            svc.save_library_draft({"action": "clear_hidden_selection", "category": SCRAPABLE})
            raw_after = svc.task_store.get_library_draft()
            self.assertEqual(set(raw_after["selected_items"]), {by_name["a1.mp4"], by_name["a3.mp4"]})

            # 5) 撤销选择时过滤已暂缓/确认保留项，不复活隐藏选区，并同步 selected_groups
            svc.save_library_draft({"action": "clear_selection"})
            a_group_key = next(it["group_key"] for it in all_items if it["filename"] == "a1.mp4")
            svc.save_library_draft({"action": "select_group", "group_key": a_group_key, "selected": True})
            svc.save_library_draft({"action": "set_decision", "item_ids": [by_name["a2.mp4"]], "decision": "defer"})
            # 模拟历史栈顶部是暂缓前选满 3 部的快照
            draft_now = svc.task_store.get_library_draft()
            hist = list(draft_now.get("history") or [])
            hist.append({
                "version": draft_now["version"],
                "revision": draft_now["revision"],
                "selected_groups": [a_group_key],
                "selected_items": [by_name["a1.mp4"], by_name["a2.mp4"], by_name["a3.mp4"]],
                "excluded_items": [],
                "item_overrides": {},
                "target_choice": draft_now["target_choice"],
            })
            draft_now["history"] = hist
            svc.task_store.save_library_draft(draft_now)
            undo_res = svc.save_library_draft({"action": "undo"})
            self.assertTrue(undo_res["undone"])
            self.assertNotIn(by_name["a2.mp4"], undo_res["draft"]["selected_items"])
            self.assertEqual(set(undo_res["draft"]["selected_items"]), {by_name["a1.mp4"], by_name["a3.mp4"]})
            reopened = svc.save_library_draft({"action": "set_decision", "item_ids": [by_name["a2.mp4"]], "decision": ""})
            self.assertNotIn(by_name["a2.mp4"], reopened["draft"]["selected_items"])

    def test_concurrent_library_draft_revision_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            _touch(lib / SCRAPABLE / "G" / "x1.mp4", b"x1")
            _touch(lib / SCRAPABLE / "G" / "x2.mp4", b"x2")

            svc = _make_service(lib, data_dir)
            svc.scan_library({}, ScanProgress())
            items = svc.get_library_items(offset=0, limit=10)["items"]
            ids = [it["item_id"] for it in items]

            barrier = threading.Barrier(2)
            orig_get = svc.task_store.get_library_draft

            def _sync_get():
                res = orig_get()
                try:
                    barrier.wait(timeout=3)
                except threading.BrokenBarrierError:
                    pass
                return res

            outcomes: list[tuple[str, object]] = []
            lock = threading.Lock()

            def _worker(item_id: str) -> None:
                try:
                    r = svc.save_library_draft({"revision": 0, "selected_items": [item_id]})
                    with lock:
                        outcomes.append(("ok", r["draft"]["revision"]))
                except PreviewChanged as exc:
                    with lock:
                        outcomes.append(("conflict", str(exc)))
                except Exception as exc:
                    with lock:
                        outcomes.append(("error", repr(exc)))

            with patch.object(svc.task_store, "get_library_draft", side_effect=_sync_get):
                t1 = threading.Thread(target=_worker, args=(ids[0],))
                t2 = threading.Thread(target=_worker, args=(ids[1],))
                t1.start()
                t2.start()
                t1.join(timeout=5)
                t2.join(timeout=5)

            kinds = sorted(o[0] for o in outcomes)
            self.assertEqual(kinds, ["conflict", "ok"], f"unexpected outcomes: {outcomes}")


@unittest.skipUnless(HAS_FLASK, "Flask not installed")
class LibraryBlueprintRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.lib = base / "PeachVault"
        self.data_dir = base / "data"
        self.video = _touch(self.lib / SCRAPABLE / "糖心合集" / "demo.mp4", b"fake-mp4")
        self.svc = _make_service(self.lib, self.data_dir)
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

    def test_auth_csrf_and_readonly_route_surface(self) -> None:
        self._authed = False
        self.assertEqual(self.client.get("/api/peach/library/batches").status_code, 401)
        self._authed = True

        bad_origin = self.client.post(
            "/api/peach/library/draft",
            data=json.dumps({"action": "clear_selection"}),
            content_type="application/json",
            headers={"Origin": "http://evil.example"},
        )
        self.assertEqual(bad_origin.status_code, 403)

        # P0-B 已开放 preview / execute 写路由，空请求应返回 400 而非 404
        self.assertEqual(self.client.post("/api/peach/library/preview", json={}).status_code, 400)
        self.assertEqual(self.client.post("/api/peach/library/execute", json={}).status_code, 400)

    def test_library_endpoints_end_to_end(self) -> None:
        # 同步扫描
        scan_bad = self.client.post("/api/peach/library/scan", json={"background": "no"})
        self.assertEqual(scan_bad.status_code, 400)
        scan_sync = self.client.post("/api/peach/library/scan", json={"background": False, "force_full": True})
        self.assertEqual(scan_sync.status_code, 200)
        ver = scan_sync.get_json()["version"]

        # 默认 background=True 返回 202
        with patch.object(self.svc, "start_scan", return_value=("bg-1", False)) as mock_start:
            scan_bg = self.client.post("/api/peach/library/scan", json={})
            self.assertEqual(scan_bg.status_code, 202)
            self.assertEqual(scan_bg.get_json()["task_id"], "bg-1")
            self.assertTrue(mock_start.call_args.args[2]["background"])

        # batches / groups / items
        r_batches = self.client.get("/api/peach/library/batches")
        self.assertEqual(r_batches.status_code, 200)
        self.assertEqual(r_batches.headers.get("Cache-Control"), "no-store")
        self.assertTrue(r_batches.get_json()["read_only"])

        r_groups = self.client.get("/api/peach/library/groups?view=dir&sample_seed=bad")
        self.assertEqual(r_groups.status_code, 200)
        self.assertTrue(r_groups.get_json()["draft"]["needs_target_confirm"])

        r_items = self.client.get("/api/peach/library/items?limit=10")
        self.assertEqual(r_items.status_code, 200)
        items = r_items.get_json()["items"]
        self.assertEqual(len(items), 1)
        iid = items[0]["item_id"]

        # thumbnail / preview 校验与缓存头
        self.assertEqual(self.client.get("/api/peach/library/items/BAD!/thumbnail").status_code, 400)
        with patch("module.peach.service.extract_library_thumbnail", return_value=(b"\xff\xd8\xff", "image/jpeg")):
            r_thumb = self.client.get(f"/api/peach/library/items/{iid}/thumbnail?slot=2")
            self.assertEqual(r_thumb.status_code, 200)
            self.assertEqual(r_thumb.mimetype, "image/jpeg")
            self.assertEqual(r_thumb.headers.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(r_thumb.headers.get("Cache-Control"), "private, max-age=3600")

        self.assertEqual(self.client.get("/api/peach/library/items/BAD!/preview").status_code, 400)
        r_prev = self.client.get(f"/api/peach/library/items/{iid}/preview")
        self.assertEqual(r_prev.status_code, 200)
        self.assertEqual(r_prev.data, b"fake-mp4")
        r_prev.close()

        # draft + 修订冲突 409 + decisions
        r_draft = self.client.post(
            "/api/peach/library/draft",
            json={"version": ver, "selected_items": [iid]},
        )
        self.assertEqual(r_draft.status_code, 200)
        rev = r_draft.get_json()["draft"]["revision"]

        r_conflict = self.client.post(
            "/api/peach/library/draft",
            json={"revision": rev + 10, "action": "clear_selection"},
        )
        self.assertEqual(r_conflict.status_code, 409)

        r_bad_dec = self.client.post(
            "/api/peach/library/decisions",
            json={"item_ids": [iid], "decision": "delete"},
        )
        self.assertEqual(r_bad_dec.status_code, 400)

        r_dec = self.client.post(
            "/api/peach/library/decisions",
            json={"item_ids": [iid], "decision": "defer", "note": "待核对", "version": ver, "revision": rev},
        )
        self.assertEqual(r_dec.status_code, 200)
        self.assertEqual(r_dec.get_json()["decision"], "defer")
        self.assertNotIn(iid, r_dec.get_json()["draft"]["selected_items"])


if __name__ == "__main__":
    unittest.main()
